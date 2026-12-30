"""Real-PostgreSQL conformance/parity tests (opt-in via TEST_PG_DSN)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime

import pytest
from reactifact.checkpoints import PostgreSQLKVBackend
from reactifact.postgres import PostgresPool
from reactifact.tracing import AgentSpan, ArtifactRef, RunTrace, TraceStore
from reactifact.tracing.postgres import PostgresStore

PG_DSN = os.environ.get("TEST_PG_DSN")


def _drop_schema(schema: str) -> None:
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        conn.commit()


def _marker_trace(
    *,
    trace_id: str,
    scope: str,
    session_id: str,
    marker_id: str,
    owner: str,
) -> RunTrace:
    started = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    return RunTrace(
        id=trace_id,
        session_id=session_id,
        scope=scope,
        outcome="completed",
        started_at=started,
        spans=[
            AgentSpan(
                agent="pay",
                reads=[
                    ArtifactRef(
                        artifact_id="q1",
                        version=1,
                        data_type="Question",
                        data=json.dumps({"text": "where is my refund?"}),
                    )
                ],
                writes=[
                    ArtifactRef(
                        artifact_id=marker_id,
                        version=0,
                        op_type="create",
                        data_type="QuarantineMarker",
                        data=json.dumps(
                            {
                                "schema_version": 1,
                                "expectation_id": "positive-amount",
                                "artifact_id": "pay:1",
                                "artifact_type": "Payment",
                                "artifact_type_id": "Payment",
                                "artifact_version": 1,
                                "reason": "amount must be positive",
                                "owner": owner,
                                "manifest_sha256": "manifest-1",
                                "propagated_from": "",
                                "aggregate": "",
                            }
                        ),
                    )
                ],
            )
        ],
    )


@pytest.mark.skipif(not PG_DSN, reason="TEST_PG_DSN not set")
def test_postgres_shared_pool_and_trace_kv_stores_conformance() -> None:
    pytest.importorskip("psycopg")
    assert PG_DSN is not None
    schema = f"reactifact_conf_{uuid.uuid4().hex[:10]}"

    async def scenario() -> None:
        pool = PostgresPool(PG_DSN, max_connections=2)
        store = PostgresStore(PG_DSN, schema=schema, pool=pool)
        kv = PostgreSQLKVBackend(PG_DSN, schema=schema, pool=pool)
        marker_id = "quarantine:pay:positive-amount:pay:1:1"
        try:
            assert await pool.ping() is True
            await kv.set("sess", {"v": 1})
            assert await kv.get("sess") == {"v": 1}
            await kv.append_if_room("sess", {"append": 1}, compact_every=5)
            assert await kv.entries("sess") == [{"append": 1}]

            await store.export(
                _marker_trace(
                    trace_id="run-1",
                    scope="ws",
                    session_id="s1",
                    marker_id=marker_id,
                    owner="team:payments",
                )
            )
            trace = await store.get("run-1")
            assert trace is not None and trace.session_id == "s1"
            queue = await store.quarantine_queue(scope="ws")
            assert queue["total"] == 1
            item = queue["items"][0]
            assert item["owner"] == "team:payments"
            assert item["status"] == "unresolved"
            assert item["asked_in_run_id"] == "run-1"
            updated = await store.record_quarantine_disposition(
                marker_id,
                disposition="acknowledged",
                actor="ops",
                reason="reviewed",
                scope="ws",
                session_id="s1",
            )
            assert updated is not None
            assert updated["status"] == "acknowledged"
            assert (await store.quarantine_queue(scope="ws", status="unresolved"))[
                "total"
            ] == 0
            hitl = await store.hitl_questions(scope="ws")
            assert hitl["total"] == 0 and hitl["stats"]["total"] == 0
        finally:
            await store.aclose()
            await kv.aclose()
            # Borrowed pool stays usable after the stores close; owner closes it.
            assert await pool.ping() is True
            await pool.aclose()

    try:
        asyncio.run(scenario())
    finally:
        _drop_schema(schema)


@pytest.mark.skipif(not PG_DSN, reason="TEST_PG_DSN not set")
def test_postgres_and_sqlite_trace_queue_projection_parity() -> None:
    pytest.importorskip("psycopg")
    assert PG_DSN is not None
    schema = f"reactifact_conf_{uuid.uuid4().hex[:10]}"
    sqlite_store = TraceStore(":memory:")
    pg_store = PostgresStore(PG_DSN, schema=schema)
    marker_id = "quarantine:pay:positive-amount:pay:1:1"
    trace = _marker_trace(
        trace_id="run-parity",
        scope="ws",
        session_id="s1",
        marker_id=marker_id,
        owner="team:payments",
    )

    async def scenario() -> None:
        try:
            await sqlite_store.export(trace)
            await pg_store.export(trace)
            sqlite_q = await sqlite_store.quarantine_queue(scope="ws")
            pg_q = await pg_store.quarantine_queue(scope="ws")
            for result in (sqlite_q, pg_q):
                assert result["total"] == 1
                assert result["stats"] == sqlite_q["stats"]
                item = result["items"][0]
                assert item["id"] == marker_id
                assert item["owner"] == "team:payments"
                assert item["status"] == "unresolved"
                assert item["asked_in_run_id"] == "run-parity"
            for store in (sqlite_store, pg_store):
                updated = await store.record_quarantine_disposition(
                    marker_id,
                    disposition="released",
                    actor="ops",
                    reason="checked",
                    scope="ws",
                )
                assert updated is not None
                assert updated["status"] == "released"
                assert updated["disposition_actor"] == "ops"
            sqlite_resolved = await sqlite_store.quarantine_queue(status="resolved")
            pg_resolved = await pg_store.quarantine_queue(status="resolved")
            assert sqlite_resolved["total"] == pg_resolved["total"] == 1
            assert (
                sqlite_resolved["items"][0]["status"]
                == pg_resolved["items"][0]["status"]
                == "released"
            )
        finally:
            await pg_store.aclose()

    try:
        asyncio.run(scenario())
    finally:
        _drop_schema(schema)
