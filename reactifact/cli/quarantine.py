"""`reactifact quarantine` — inspect/resolve the quarantine review queue."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from .common import DEFAULT_TRACE_PATH


def _age(ms: float | None) -> str:
    if ms is None:
        return "—"
    seconds = max(0.0, float(ms) / 1000.0)
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


async def _run(args: argparse.Namespace) -> int:
    from ..tracing import TraceStore

    store: Any
    if args.dsn:
        from ..tracing.postgres import PostgresStore

        store = PostgresStore(args.dsn)
    else:
        if not Path(args.path).exists():
            print(
                f"no trace store at {args.path!r}; run `reactifact run ...` first "
                "or pass the .db path (or --dsn for Postgres)",
                file=sys.stderr,
            )
            return 1
        store = TraceStore(args.path)
    try:
        if args.disposition:
            if not args.marker or not args.actor or not args.reason:
                print(
                    "--disposition requires --marker, --actor and --reason",
                    file=sys.stderr,
                )
                return 2
            updated = await store.record_quarantine_disposition(
                args.marker,
                disposition=args.disposition,
                actor=args.actor,
                reason=args.reason,
                note=args.note,
                scope=args.scope,
                session_id=args.session,
            )
            if updated is None:
                print(f"quarantine marker {args.marker!r} not found", file=sys.stderr)
                return 1
            if args.json:
                print(json.dumps(updated, indent=2, ensure_ascii=False))
            else:
                print(
                    f"{updated['marker_id']}: {updated['status']} "
                    f"(actor: {updated['disposition_actor']})"
                )
            return 0
        status = None if args.all else (args.status or "unresolved")
        min_age_ms = (
            args.min_age_hours * 3600000.0 if args.min_age_hours is not None else None
        )
        result = await store.quarantine_queue(
            scope=args.scope,
            session_id=args.session,
            status=status,
            owner=args.owner,
            q=args.q,
            min_age_ms=min_age_ms,
            sort=args.sort,
            order="asc" if args.asc else "desc",
            limit=args.limit,
        )
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            stats = result["stats"]
            print(
                f"{result['total']} marker(s) · {stats['unresolved']} unresolved · "
                f"{stats['resolved']} resolved · {stats['sessions']} session(s)"
            )
            if result["items"]:
                print(
                    f"{'STATUS':<13} {'OWNER':<18} {'AGE':>7}  "
                    f"{'EXPECTATION':<24} {'ARTIFACT':<22} MARKER"
                )
                for item in result["items"]:
                    owner = item["owner"] or "unassigned"
                    print(
                        f"{item['status']:<13} {owner[:18]:<18} "
                        f"{_age(item['age_ms']):>7}  "
                        f"{item['expectation_id'][:24]:<24} "
                        f"{(item['artifact_type'] or item['artifact_id'])[:22]:<22} "
                        f"{item['marker_id']}"
                    )
        if args.fail_on_open and result["stats"]["unresolved"]:
            return 1
        return 0
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()
        aclose = getattr(store, "aclose", None)
        if callable(aclose):
            await aclose()


def cmd_quarantine(args: argparse.Namespace) -> int:
    return asyncio.run(_run(args))


def add_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("quarantine", help="inspect/resolve the quarantine review queue")
    p.add_argument(
        "path",
        nargs="?",
        default=DEFAULT_TRACE_PATH,
        help=f"trace SQLite db (default: {DEFAULT_TRACE_PATH}); ignored with --dsn",
    )
    p.add_argument("--dsn", metavar="DSN", help="read traces from Postgres")
    p.add_argument("--scope", default=None, help="workspace scope filter")
    p.add_argument("--session", default=None, help="session id filter")
    p.add_argument(
        "--status",
        choices=(
            "unresolved",
            "resolved",
            "acknowledged",
            "compensated",
            "released",
            "expired",
        ),
        default=None,
        help="queue status filter (default: unresolved; --all clears it)",
    )
    p.add_argument("--owner", default=None, help="exact owner filter")
    p.add_argument("-q", "--query", dest="q", default=None, help="search text")
    p.add_argument(
        "--min-age-hours",
        type=float,
        default=None,
        help="only markers at least this many hours old",
    )
    p.add_argument(
        "--sort",
        choices=("asked_at", "age_ms", "owner", "status", "expectation_id"),
        default="asked_at",
    )
    p.add_argument("--asc", action="store_true", help="ascending sort")
    p.add_argument("--limit", type=int, default=100, help="max rows to print")
    p.add_argument(
        "--all",
        action="store_true",
        help="include resolved markers instead of only the open queue",
    )
    p.add_argument("--json", action="store_true", help="print raw JSON")
    p.add_argument(
        "--fail-on-open",
        action="store_true",
        help="exit 1 when unresolved markers are present (CI gate)",
    )
    p.add_argument(
        "--disposition",
        choices=("acknowledged", "compensated", "released", "expired"),
        default=None,
        help="record a disposition for --marker",
    )
    p.add_argument("--marker", default=None, help="marker id for --disposition")
    p.add_argument("--actor", default=None, help="actor for --disposition")
    p.add_argument("--reason", default=None, help="reason for --disposition")
    p.add_argument("--note", default="", help="optional note for --disposition")
    p.set_defaults(func=cmd_quarantine)
