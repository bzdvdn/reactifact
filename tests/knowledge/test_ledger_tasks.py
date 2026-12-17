from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from reactifact.knowledge import (
    DictRegistry,
    FailureKind,
    IngestCancelled,
    IngestReport,
    IngestSpec,
    NullLedger,
    SourceError,
    SqliteJobLedger,
)
from reactifact.knowledge.tasks import failure_kind, run_specs, run_specs_sync


class FakePipeline:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.closed = False

    async def run(self, **kwargs):
        if self.error is not None:
            raise self.error
        return IngestReport(
            documents_ingested=2,
            chunks_indexed=5,
            source_id="docs",
            duration_ms=7.0,
        )

    async def aclose(self) -> None:
        self.closed = True


def _ledger(tmp_path: Path) -> SqliteJobLedger:
    return SqliteJobLedger(tmp_path / "jobs.sqlite3")


def test_ledger_deduplicates_an_active_source(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    spec = IngestSpec("docs")

    first = asyncio.run(ledger.enqueue(spec))
    second = asyncio.run(ledger.enqueue(spec))

    assert first is not None
    assert second is None
    assert asyncio.run(ledger.active("docs")).id == first.id


def test_ledger_claim_finish_and_list(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    job = asyncio.run(ledger.enqueue(IngestSpec("docs")))
    assert job is not None

    claimed = asyncio.run(ledger.claim(job.id, "worker-1"))
    assert claimed is not None
    assert claimed.attempt == 1

    report = IngestReport(documents_ingested=1, chunks_indexed=3, source_id="docs")
    asyncio.run(ledger.finish(job.id, report))

    stored = asyncio.run(ledger.get(job.id))
    assert stored is not None
    assert stored.status.value == "ok"
    assert stored.stats["chunks_indexed"] == 3
    assert asyncio.run(ledger.active("docs")) is None


def test_run_specs_records_success_in_the_ledger(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    pipeline = FakePipeline()
    registry = DictRegistry({"docs": lambda: pipeline})

    reports = run_specs_sync(
        [IngestSpec("docs", state_path=str(tmp_path / "state.json"))],
        registry,
        ledger=ledger,
    )

    assert reports[0].status.value == "ok"
    assert pipeline.closed is True
    jobs = asyncio.run(ledger.list())
    assert jobs[0].status.value == "ok"
    assert jobs[0].stats["documents_ingested"] == 2


def test_run_specs_skips_when_a_run_is_already_active(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    existing = asyncio.run(ledger.enqueue(IngestSpec("docs")))
    assert existing is not None
    registry = DictRegistry({"docs": FakePipeline})

    reports = run_specs_sync([IngestSpec("docs")], registry, ledger=ledger)

    assert reports[0].skipped is True
    assert reports[0].reason == "already running"
    jobs = asyncio.run(ledger.list())
    assert len(jobs) == 1
    assert jobs[0].id == existing.id


def test_failed_run_marks_the_ledger_and_classifies_the_error(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    registry = DictRegistry(
        {"docs": lambda: FakePipeline(SourceError("provider down"))}
    )

    reports = run_specs_sync([IngestSpec("docs")], registry, ledger=ledger)

    assert reports[0].error is not None
    jobs = asyncio.run(ledger.list())
    assert jobs[0].status.value == "failed"
    assert jobs[0].error_kind == "transient"


def test_failure_kind() -> None:
    assert failure_kind(SourceError("x")) is FailureKind.TRANSIENT
    assert failure_kind(ValueError("x")) is FailureKind.PERMANENT


def test_unknown_source_is_a_permanent_failure(tmp_path: Path) -> None:
    registry = DictRegistry({})
    reports = run_specs_sync([IngestSpec("missing")], registry)
    assert reports[0].error is not None
    with pytest.raises(Exception, match="unknown knowledge source"):
        registry.build("missing")


def test_null_ledger_has_no_history() -> None:
    ledger = NullLedger()
    spec = IngestSpec("docs")
    assert asyncio.run(ledger.enqueue(spec)) is not None
    assert asyncio.run(ledger.list()) == []


class CancellablePipeline:
    async def run(self, **kwargs):
        should_cancel = kwargs["should_cancel"]
        for _ in range(200):
            if should_cancel():
                raise IngestCancelled("cancelled by operator")
            await asyncio.sleep(0.01)
        return IngestReport(documents_ingested=1, chunks_indexed=1, source_id="docs")

    async def aclose(self) -> None:
        pass


def test_cancel_stops_a_running_source(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    registry = DictRegistry({"docs": CancellablePipeline})

    async def main() -> list[IngestReport]:
        task = asyncio.create_task(
            run_specs(
                [IngestSpec("docs")],
                registry,
                ledger=ledger,
                cancel_poll=0.01,
            )
        )
        for _ in range(200):
            active = await ledger.active("docs")
            if active is not None:
                await ledger.cancel(active.id)
                return await task
            await asyncio.sleep(0.01)
        raise AssertionError("the run never became active")

    reports = asyncio.run(main())
    assert reports[0].skipped is True
    assert reports[0].reason == "cancelled"
    jobs = asyncio.run(ledger.list())
    assert jobs[0].status.value == "cancelled"


@pytest.mark.skipif(not os.environ.get("TEST_PG_DSN"), reason="TEST_PG_DSN not set")
def test_postgres_ledger_enqueue_claim_finish_and_dedupe() -> None:
    import os
    import uuid

    pytest.importorskip("psycopg")
    from reactifact.knowledge import PostgresJobLedger

    source_id = f"pg-ledger-{uuid.uuid4().hex[:8]}"
    ledger = PostgresJobLedger(os.environ["TEST_PG_DSN"])
    spec = IngestSpec(source_id)

    async def scenario() -> None:
        first = await ledger.enqueue(spec)
        second = await ledger.enqueue(spec)
        assert first is not None
        assert second is None

        active = await ledger.active(source_id)
        assert active is not None
        assert active.id == first.id
        assert active.status.value == "queued"

        claimed = await ledger.claim(first.id, "worker-pg")
        assert claimed is not None
        assert claimed.attempt == 1
        assert claimed.worker == "worker-pg"

        report = IngestReport(
            documents_ingested=2, chunks_indexed=5, source_id=source_id
        )
        await ledger.finish(first.id, report)
        stored = await ledger.get(first.id)
        assert stored is not None
        assert stored.status.value == "ok"
        assert stored.stats["chunks_indexed"] == 5
        assert await ledger.active(source_id) is None
        assert [job.id for job in await ledger.list(source_id=source_id)] == [first.id]

    asyncio.run(scenario())
