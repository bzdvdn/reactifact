"""`reactifact knowledge sync|jobs` — run and inspect ingestion jobs.

The command is a one-shot runner by default (cron, Kubernetes CronJob,
systemd); `--cron` turns it into a single-process scheduler for small
installations. It owns no broker: Celery/Dramatiq call `run_specs_sync`
directly.

Environment (flags win):

- ``REACTIFACT_KNOWLEDGE_REGISTRY`` — ``module:attr``
- ``REACTIFACT_KNOWLEDGE_SOURCES`` — comma-separated source ids
- ``REACTIFACT_KNOWLEDGE_STATE`` — docstore path
- ``REACTIFACT_KNOWLEDGE_JOBS_DB`` — SQLite ledger path
- ``REACTIFACT_KNOWLEDGE_JOBS_DSN`` — Postgres ledger DSN
- ``REACTIFACT_KNOWLEDGE_CRON`` / ``REACTIFACT_KNOWLEDGE_TZ``
- ``REACTIFACT_KNOWLEDGE_INCREMENTAL`` — ``0``/``1``
- ``REACTIFACT_KNOWLEDGE_JSON`` — ``0``/``1``
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import signal
import socket
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

from ..knowledge.ledger import (
    IngestSpec,
    JobLedger,
    JobRecord,
    NullLedger,
    PostgresJobLedger,
    SqliteJobLedger,
)
from ..knowledge.models import IngestStatus
from ..knowledge.tasks import DictRegistry, PipelineRegistry, run_specs_sync

_PREFIX = "REACTIFACT_KNOWLEDGE_"
_DEFAULT_STATE = ".reactifact/knowledge/state.sqlite3"
_DEFAULT_JOBS_DB = ".reactifact/knowledge/jobs.sqlite3"


def _env(name: str) -> str | None:
    value = os.environ.get(_PREFIX + name)
    return value if value not in (None, "") else None


def _flag(value: str | None, name: str) -> str | None:
    return value if value is not None else _env(name)


def _load_registry(path: str) -> PipelineRegistry:
    module_name, _, attr = path.partition(":")
    if not module_name or not attr:
        raise SystemExit(
            f"registry must be 'module:attr' (got {path!r}) — e.g. myapp.knowledge:REGISTRY"
        )
    if "" not in sys.path:
        sys.path.insert(0, "")
    module = importlib.import_module(module_name)
    try:
        value = getattr(module, attr)
    except AttributeError as exc:
        raise SystemExit(f"{module_name!r} has no attribute {attr!r}") from exc
    if isinstance(value, dict):
        return DictRegistry(value)
    marker = getattr(value, "build", None)
    if callable(marker):
        return cast(PipelineRegistry, value)
    raise SystemExit(
        f"{path} must be a dict of factories or an object with build(source_id)"
    )


def _registry_sources(registry: PipelineRegistry) -> list[str]:
    sources = getattr(registry, "sources", None)
    if isinstance(sources, (list, tuple)):
        return list(sources)
    return []


def _ledger_from_args(args: argparse.Namespace) -> JobLedger | None:
    if getattr(args, "no_ledger", False):
        return NullLedger()
    dsn = _flag(getattr(args, "dsn", None), "JOBS_DSN")
    if dsn:
        return PostgresJobLedger(dsn)
    path = _flag(getattr(args, "jobs_db", None), "JOBS_DB") or _DEFAULT_JOBS_DB
    return SqliteJobLedger(path)


def _resolve_sources(args: argparse.Namespace, registry: PipelineRegistry) -> list[str]:
    requested = list(getattr(args, "source", None) or [])
    if not requested:
        env_sources = _env("SOURCES")
        if env_sources:
            requested = [
                part.strip() for part in env_sources.split(",") if part.strip()
            ]
    if not requested:
        requested = _registry_sources(registry)
    if not requested:
        raise SystemExit("no sources: pass --source or register them on the registry")
    return requested


def _specs(args: argparse.Namespace, sources: list[str]) -> list[IngestSpec]:
    env_incremental = _env("INCREMENTAL")
    if getattr(args, "full", False):
        incremental = False
    elif env_incremental is not None:
        incremental = env_incremental not in {"0", "false", "no"}
    else:
        incremental = bool(getattr(args, "incremental", True))
    state = _flag(getattr(args, "state", None), "STATE") or _DEFAULT_STATE
    return [
        IngestSpec(source_id=source, incremental=incremental, state_path=state)
        for source in sources
    ]


def _want_json(args: argparse.Namespace) -> bool:
    if getattr(args, "json", False):
        return True
    value = _env("JSON")
    return value is not None and value not in {"0", "false", "no"}


def _print_reports(reports: list[Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps([asdict(report) for report in reports], indent=2, default=str))
        return
    for report in reports:
        status = report.status.value
        line = (
            f"{report.source_id or '?':<24} {status:<8}"
            f" docs={report.documents_ingested} chunks={report.chunks_indexed}"
        )
        if report.skipped:
            line += f" ({report.reason})"
        if report.error:
            line += f" error={report.error}"
        print(line)


def _exit_code(reports: list[Any]) -> int:
    failed = any(
        report.status in {IngestStatus.FAILED, IngestStatus.PARTIAL}
        for report in reports
    )
    return 1 if failed else 0


def cmd_sync(args: argparse.Namespace) -> int:
    try:
        registry = _load_registry(args.registry)
    except (ImportError, SystemExit) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sources = _resolve_sources(args, registry)
    specs = _specs(args, sources)
    ledger = _ledger_from_args(args)
    worker = args.worker or f"cli@{socket.gethostname()}"

    cron = _flag(getattr(args, "cron", None), "CRON")
    if cron:
        return _run_cron(args, specs, registry, ledger, worker, cron)

    reports = run_specs_sync(specs, registry, ledger=ledger, worker=worker)
    _print_reports(reports, as_json=_want_json(args))
    return _exit_code(reports)


def _run_cron(
    args: argparse.Namespace,
    specs: list[IngestSpec],
    registry: PipelineRegistry,
    ledger: JobLedger | None,
    worker: str,
    expression: str,
) -> int:
    try:
        croniter_cls = importlib.import_module("croniter").croniter
    except ModuleNotFoundError:
        from .._extras import require_extra

        try:
            require_extra("knowledge.scheduler", "croniter", "knowledge-scheduler")
        except ImportError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        croniter_cls = importlib.import_module("croniter").croniter

    tz_name = _flag(getattr(args, "tz", None), "TZ") or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:  # noqa: BLE001 — bad tz is a config error
        print(f"error: unknown timezone {tz_name!r}: {exc}", file=sys.stderr)
        return 2

    stop = threading.Event()

    def _stop(_signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(
        f"scheduler: {expression} ({tz_name}), sources={[s.source_id for s in specs]}"
    )

    iterator = croniter_cls(expression, datetime.now(tz))
    while not stop.is_set():
        next_at = iterator.get_next(datetime)
        delay = max(0.0, next_at.timestamp() - time.time())
        if stop.wait(delay):
            break
        started = time.time()
        reports = run_specs_sync(specs, registry, ledger=ledger, worker=worker)
        _print_reports(reports, as_json=_want_json(args))
        print(f"tick: {time.time() - started:.1f}s, next={next_at.isoformat()}")
    print("scheduler: stopped")
    return 0


def _print_jobs(jobs: list[JobRecord], *, as_json: bool) -> None:
    if as_json:
        payload = []
        for job in jobs:
            record = asdict(job)
            record["status"] = job.status.value
            payload.append(record)
        print(json.dumps(payload, indent=2, default=str))
        return
    if not jobs:
        print("no jobs")
        return
    print(
        f"{'ID':<10} {'SOURCE':<22} {'STATUS':<9} {'STARTED':<20} {'DOCS':>5} {'CHUNKS':>7}  ERROR"
    )
    for job in jobs:
        stats = job.stats or {}
        print(
            f"{job.id[:8]:<10} {job.source_id:<22} {job.status.value:<9}"
            f" {(job.started_at or ''):<20}"
            f" {int(stats.get('documents_ingested', 0)):>5}"
            f" {int(stats.get('chunks_indexed', 0)):>7}  {job.error or ''}"
        )


def cmd_jobs(args: argparse.Namespace) -> int:
    ledger = _ledger_from_args(args)
    if ledger is None:
        print("error: no ledger configured", file=sys.stderr)
        return 2
    jobs = asyncio.run(
        ledger.list(
            source_id=args.source or None,
            status=args.status or None,
            limit=max(1, args.limit),
        )
    )
    _print_jobs(jobs, as_json=_want_json(args))
    return 0


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_knowledge = sub.add_parser("knowledge", help="knowledge ingestion jobs")
    actions = p_knowledge.add_subparsers(dest="knowledge_command")

    p_sync = actions.add_parser("sync", help="run registered knowledge sources")
    p_sync.add_argument(
        "registry",
        help="module:attr — a {source_id: factory} dict or an object with build()",
    )
    p_sync.add_argument(
        "--source", action="append", metavar="ID", help="source id (repeatable)"
    )
    p_sync.add_argument(
        "--incremental",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="skip unchanged documents (default)",
    )
    p_sync.add_argument("--full", action="store_true", help="force a full run")
    p_sync.add_argument("--state", help=f"docstore path (default {_DEFAULT_STATE})")
    p_sync.add_argument(
        "--jobs-db", help=f"SQLite jobs db (default {_DEFAULT_JOBS_DB})"
    )
    p_sync.add_argument("--dsn", help="Postgres jobs DSN")
    p_sync.add_argument(
        "--no-ledger", action="store_true", help="no history, no dedupe"
    )
    p_sync.add_argument("--worker", help="worker name recorded in the ledger")
    p_sync.add_argument("--json", action="store_true", help="machine-readable output")
    p_sync.add_argument("--cron", help="run on a cron schedule (single process)")
    p_sync.add_argument("--tz", default=None, help="scheduler timezone (default UTC)")
    p_sync.set_defaults(func=cmd_sync)

    p_jobs = actions.add_parser("jobs", help="list jobs from the ledger")
    p_jobs.add_argument("--source", help="filter by source id")
    p_jobs.add_argument("--status", help="filter by status")
    p_jobs.add_argument("--limit", type=int, default=20)
    p_jobs.add_argument("--jobs-db", help="SQLite jobs db")
    p_jobs.add_argument("--dsn", help="Postgres jobs DSN")
    p_jobs.add_argument("--json", action="store_true")
    p_jobs.set_defaults(func=cmd_jobs)
