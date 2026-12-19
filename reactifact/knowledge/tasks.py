"""Queue-agnostic ingest runner.

`reactifact` does not ship a broker or a scheduler. It ships the piece every
broker needs: a serializable `IngestSpec`, a registry that builds the right
pipeline in the worker process, a ledger claim that prevents duplicate runs, and
`run_specs_sync` for Celery/Dramatiq/cron entry points.

    reports = run_specs_sync(
        [IngestSpec("confluence")],
        registry,
        ledger=PostgresJobLedger(dsn),
        worker="celery@ingest-1",
    )
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from typing import Protocol

from ..logging import get_logger
from ._closers import aclose_of
from .errors import ConfigError, IngestCancelled, SourceError
from .ledger import IngestSpec, JobLedger, NullLedger
from .models import IngestStatus
from .pipeline import IngestReport, KnowledgePipeline

logger = get_logger(__name__)


class PipelineRegistry(Protocol):
    """Builds the pipeline for a source id inside the worker process."""

    def build(self, source_id: str) -> KnowledgePipeline: ...


class DictRegistry:
    """A registry over plain factories: source id -> pipeline factory."""

    def __init__(
        self, factories: Mapping[str, Callable[[], KnowledgePipeline]]
    ) -> None:
        self._factories = dict(factories)

    @property
    def sources(self) -> list[str]:
        return sorted(self._factories)

    def build(self, source_id: str) -> KnowledgePipeline:
        try:
            factory = self._factories[source_id]
        except KeyError as exc:
            known = ", ".join(sorted(self._factories)) or "none"
            raise ConfigError(
                f"unknown knowledge source {source_id!r}; registered: {known}"
            ) from exc
        return factory()


class FailureKind(StrEnum):
    """Whether a queue should retry a failed ingest."""

    TRANSIENT = "transient"
    PERMANENT = "permanent"


_TRANSIENT = (SourceError, TimeoutError, ConnectionError)


def failure_kind(exc: BaseException) -> FailureKind:
    """Classify an ingest failure for queue retry policies."""
    if isinstance(exc, _TRANSIENT):
        return FailureKind.TRANSIENT
    return FailureKind.PERMANENT


def _skipped(spec: IngestSpec) -> IngestReport:
    return IngestReport(
        documents_ingested=0,
        chunks_indexed=0,
        source_id=spec.source_id,
        skipped=True,
        reason="already running",
    )


async def _run_one(
    spec: IngestSpec,
    registry: PipelineRegistry,
    *,
    ledger: JobLedger,
    worker: str,
    heartbeat_every: float,
    cancel_poll: float,
) -> IngestReport:
    record = await ledger.enqueue(spec)
    if record is None:
        logger.info("knowledge: %s already running, skipping", spec.source_id)
        return _skipped(spec)
    claimed = await ledger.claim(record.id, worker)
    if claimed is None:
        logger.info("knowledge: %s claimed by another worker", spec.source_id)
        return _skipped(spec)

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(heartbeat_every)
            await ledger.heartbeat(record.id)

    cancel = asyncio.Event()

    async def _watch_cancel() -> None:
        while True:
            await asyncio.sleep(cancel_poll)
            current = await ledger.get(record.id)
            if current is not None and current.cancel_requested:
                cancel.set()
                return

    heartbeat = asyncio.create_task(_heartbeat())
    watcher = asyncio.create_task(_watch_cancel())
    pipeline: KnowledgePipeline | None = None
    try:
        pipeline = registry.build(spec.source_id)
        report = await pipeline.run(**spec.run_kwargs(), should_cancel=cancel.is_set)
        await ledger.finish(record.id, report)
        return report
    except IngestCancelled as exc:
        await ledger.cancelled(record.id, str(exc))
        return IngestReport(
            documents_ingested=0,
            chunks_indexed=0,
            source_id=spec.source_id,
            skipped=True,
            reason="cancelled",
        )
    except Exception as exc:  # noqa: BLE001 — one source must not abort the rest
        kind = failure_kind(exc)
        logger.exception("knowledge: %s failed (%s)", spec.source_id, kind.value)
        await ledger.fail(record.id, f"{type(exc).__name__}: {exc}", kind.value)
        return IngestReport(
            documents_ingested=0,
            chunks_indexed=0,
            source_id=spec.source_id,
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        heartbeat.cancel()
        watcher.cancel()
        for task in (heartbeat, watcher):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        closer = aclose_of(pipeline) if pipeline is not None else None
        if closer is not None:
            with contextlib.suppress(Exception):
                await closer()


async def run_specs(
    specs: Sequence[IngestSpec],
    registry: PipelineRegistry,
    *,
    ledger: JobLedger | None = None,
    worker: str = "",
    heartbeat_every: float = 10.0,
    cancel_poll: float = 5.0,
) -> list[IngestReport]:
    """Run specs sequentially, claiming each in the ledger."""
    active_ledger: JobLedger = ledger if ledger is not None else NullLedger()
    reports: list[IngestReport] = []
    for spec in specs:
        reports.append(
            await _run_one(
                spec,
                registry,
                ledger=active_ledger,
                worker=worker,
                heartbeat_every=heartbeat_every,
                cancel_poll=cancel_poll,
            )
        )
    return reports


def run_specs_sync(
    specs: Sequence[IngestSpec],
    registry: PipelineRegistry,
    *,
    ledger: JobLedger | None = None,
    worker: str = "",
    heartbeat_every: float = 10.0,
    cancel_poll: float = 5.0,
) -> list[IngestReport]:
    """Sync entry point for Celery/Dramatiq/cron.

    It owns the event loop for the duration of the call, so pipelines and their
    lazily-opened clients bind to that loop and are closed before it ends.
    """
    return asyncio.run(
        run_specs(
            specs,
            registry,
            ledger=ledger,
            worker=worker,
            heartbeat_every=heartbeat_every,
            cancel_poll=cancel_poll,
        )
    )


__all__ = [
    "DictRegistry",
    "FailureKind",
    "IngestSpec",
    "IngestStatus",
    "PipelineRegistry",
    "failure_kind",
    "run_specs",
    "run_specs_sync",
]
