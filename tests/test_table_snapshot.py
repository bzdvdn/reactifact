"""Warehouse/table snapshot capture: identity separation and verdicts."""

from __future__ import annotations

import asyncio

from reactifact import Context
from reactifact.audit import build_report, report_to_markdown
from reactifact.capture import (
    ExtractorIdentity,
    InMemoryCaptureStore,
    TableRead,
    WarehouseSource,
    build_table_snapshot,
    table_query_digest,
    verify_table_snapshot,
    verify_table_snapshot_bytes,
)


def _snapshot(**overrides: object):
    kwargs: dict[str, object] = dict(
        source_id="warehouse:sales",
        warehouse="analytics",
        table="refunds",
        partition="day=2026-12-26",
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
        query="SELECT amount, currency FROM refunds WHERE day = :day",
        params={"day": "2026-12-26"},
        extraction_contract={"columns": ["amount", "currency"]},
        rows=[{"amount": "10.00", "currency": "USD"}],
        extractor=ExtractorIdentity(id="row-extractor", version="1"),
        environment={"engine": "postgres", "engine_version": "16.2"},
    )
    kwargs.update(overrides)
    return build_table_snapshot(**kwargs)  # type: ignore[arg-type]


def test_table_snapshot_separates_semantic_content_temporal_and_environment() -> None:
    base = _snapshot()
    assert base.locator == "analytics.refunds.day=2026-12-26"
    assert base.complete and base.query_sha256 and base.result_sha256
    assert base.capture_sha256 == base.identity_digest()
    assert base.row_count == 1 and base.columns == ["amount", "currency"]

    same_bytes_later = _snapshot(snapshot_id="snap-2")
    assert same_bytes_later.query_sha256 == base.query_sha256
    assert same_bytes_later.result_sha256 == base.result_sha256
    assert same_bytes_later.capture_sha256 != base.capture_sha256

    other_params = _snapshot(params={"day": "2026-12-27"})
    assert other_params.query_sha256 != base.query_sha256
    assert other_params.result_sha256 == base.result_sha256
    assert (
        table_query_digest(
            "SELECT amount, currency FROM refunds WHERE day = :day",
            {"day": "2026-12-26"},
            {"columns": ["amount", "currency"]},
        )
        == base.query_sha256
    )
    other_env = _snapshot(environment={"engine": "postgres", "engine_version": "17.0"})
    assert other_env.query_sha256 == base.query_sha256
    assert other_env.capture_sha256 == base.capture_sha256  # env is separate metadata
    assert other_env.complete


def test_verify_table_snapshot_match_drift_and_temporal_evidence() -> None:
    snapshot = _snapshot()
    rows = [{"amount": "10.00", "currency": "USD"}]
    matched = verify_table_snapshot(
        snapshot,
        rows=rows,
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
        environment={"engine": "postgres", "engine_version": "16.2"},
        extractor=snapshot.extractor,
    )
    assert matched.status == "match"
    assert matched.content_matches is True and matched.temporal_matches is True

    changed = verify_table_snapshot(
        snapshot,
        rows=[{"amount": "11.00", "currency": "USD"}],
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
    )
    assert changed.status == "drift"
    assert changed.content_matches is False

    restated = verify_table_snapshot(
        snapshot,
        rows=rows,
        snapshot_id="snap-2",
        as_of="2026-12-26T00:00:00Z",
    )
    assert restated.status == "drift"
    assert restated.content_matches is True
    assert restated.temporal_matches is False
    assert "temporal identity differs" in restated.reason

    no_temporal = verify_table_snapshot(snapshot, rows=rows)
    assert no_temporal.status == "unverifiable"
    assert no_temporal.content_matches is True

    wrong_query = verify_table_snapshot(
        snapshot,
        rows=rows,
        query="SELECT amount FROM refunds",
        query_params={"day": "2026-12-26"},
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
    )
    assert wrong_query.status == "drift"
    assert "extraction contract differs" in wrong_query.reason

    wrong_extractor = verify_table_snapshot(
        snapshot,
        rows=rows,
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
        extractor=ExtractorIdentity(id="row-extractor", version="2"),
    )
    assert wrong_extractor.status == "drift"
    assert "extractor identity" in wrong_extractor.reason


def test_verify_table_snapshot_environment_verdicts_and_archive() -> None:
    snapshot = _snapshot()
    rows = [{"amount": "10.00", "currency": "USD"}]
    newer_engine = verify_table_snapshot(
        snapshot,
        rows=rows,
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
        environment={"engine": "postgres", "engine_version": "17.0"},
    )
    assert newer_engine.status == "same_extraction_newer_engine"
    assert newer_engine.environment_diff == ["engine_version"]
    assert newer_engine.content_matches is True

    other_env = verify_table_snapshot(
        snapshot,
        rows=rows,
        snapshot_id="snap-1",
        as_of="2026-12-26T00:00:00Z",
        environment={"engine": "postgres", "engine_version": "16.2", "timezone": "UTC"},
    )
    assert other_env.status == "environment_drift"
    assert other_env.environment_diff == ["timezone"]

    partial = _snapshot(snapshot_id="", as_of="", raw_archived=False)
    assert partial.complete is False
    assert verify_table_snapshot(partial, rows=rows).status == "unverifiable"
    archived = _snapshot(snapshot_id="", as_of="", raw_archived=True)
    assert archived.complete is True
    assert verify_table_snapshot(archived, rows=rows).status == "match"
    assert verify_table_snapshot(archived, rows=[{"amount": "999"}]).status == "drift"
    archived_bytes = b'[{"amount":"10.00","currency":"USD"}]'
    archived_snapshot = _snapshot(raw_bytes=archived_bytes)
    assert verify_table_snapshot_bytes(archived_snapshot, archived_bytes)
    assert not verify_table_snapshot_bytes(archived_snapshot, b"other")


def test_warehouse_source_capture_archives_bytes_and_shows_in_receipt() -> None:
    class FakeWarehouse(WarehouseSource):
        def read_table(
            self,
            *,
            table: str,
            query: str,
            params: dict[str, object],
            partition: str = "",
        ) -> TableRead:
            _ = (table, query, params, partition)
            return TableRead(
                rows=[{"amount": "10.00", "currency": "USD"}],
                snapshot_id="warehouse-snap-7",
                as_of="2026-12-26T00:00:00Z",
                environment={"engine": "sqlite", "schema_version": "3"},
                notes={"source": "fake"},
            )

    store = InMemoryCaptureStore()

    async def scenario() -> object:
        source = FakeWarehouse("warehouse:sales", warehouse="analytics")
        return await source.capture(
            table="refunds",
            query="SELECT amount, currency FROM refunds WHERE day = :day",
            params={"day": "2026-12-26"},
            capture_store=store,
        )

    snapshot = asyncio.run(scenario())
    assert hasattr(snapshot, "raw_archived") and snapshot.raw_archived
    assert snapshot.complete and snapshot.row_count == 1
    assert len(store) == 1

    context = Context()
    artifact = context.create(snapshot, id="table-snapshot:1")
    report = build_report(context, artifact)
    assert len(report.table_snapshots) == 1
    rendered = report_to_markdown(report)
    assert "## Table snapshots" in rendered
    assert "warehouse-snap-7" in rendered
    assert "table-snapshot:1" in rendered or "warehouse:sales" in rendered
