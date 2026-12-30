"""Quarantine owner/queue projection, HITL inbox tab, API and CLI."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import (
    Expectation,
    ExpectationAction,
    ExpectationOp,
    Flow,
    QuarantineDispositionKind,
    QuarantineQueueStatus,
    quarantine_markers,
    quarantine_queue_entries,
    record_quarantine_disposition,
)
from reactifact.tracing import AgentSpan, ArtifactRef, RunTrace, TraceStore


class Request(BaseModel):
    amount: int


class Payment(BaseModel):
    amount: int


class Receipt(BaseModel):
    amount: int


def _owner_flow(*, policy: str = "ignore") -> Flow:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
        owner="team:payments",
    )
    flow = Flow("quarantine-owner")
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    def ship(payment: Payment) -> Receipt:
        return Receipt(amount=payment.amount)

    pay_node = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=ExpectationAction.QUARANTINE,
    )
    ship_node = flow.node(
        ship,
        inputs={"payment": pay_node},
        name="ship",
        quarantine_policy=policy,  # type: ignore[arg-type]
    )
    flow.output(ship_node)
    return flow


def test_marker_owner_propagates_and_queue_rows_expose_status_age() -> None:
    result = _owner_flow(policy="propagate").run(Request(amount=-5))
    markers = quarantine_markers(result.context)
    assert len(markers) >= 2
    assert {marker.data.owner for marker in markers} == {"team:payments"}
    propagated = [marker for marker in markers if marker.data.propagated_from]
    assert propagated and all(
        marker.data.owner == "team:payments" for marker in propagated
    )

    future = datetime.now(UTC) + timedelta(seconds=120)
    rows = quarantine_queue_entries(result.context, now=future)
    assert {row.marker_id for row in rows} == {marker.id for marker in markers}
    row = rows[0]
    assert row.owner == "team:payments"
    assert row.status is QuarantineQueueStatus.UNRESOLVED
    assert row.disposition is None
    assert row.age_ms is not None and row.age_ms >= 120_000

    acknowledged = record_quarantine_disposition(
        result.context,
        markers[0].id,
        disposition=QuarantineDispositionKind.ACKNOWLEDGED,
        actor="ops",
        reason="reviewed",
    )
    assert acknowledged.data.disposition is QuarantineDispositionKind.ACKNOWLEDGED
    open_rows = quarantine_queue_entries(result.context)
    assert markers[0].id not in {item.marker_id for item in open_rows}
    all_rows = quarantine_queue_entries(result.context, include_resolved=True)
    resolved = next(item for item in all_rows if item.marker_id == markers[0].id)
    assert resolved.status is QuarantineQueueStatus.ACKNOWLEDGED
    assert resolved.disposition is QuarantineDispositionKind.ACKNOWLEDGED
    assert resolved.actor == "ops"
    assert resolved.disposition_reason == "reviewed"
    assert resolved.disposed_at


def _marker_trace(
    *,
    trace_id: str,
    scope: str,
    session_id: str,
    marker_id: str,
    owner: str = "team:payments",
    started_at: datetime,
    disposition: dict[str, Any] | None = None,
) -> RunTrace:
    writes = [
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
    ]
    if disposition is not None:
        writes.append(
            ArtifactRef(
                artifact_id=f"quarantine-disposition:{marker_id}:1",
                version=0,
                op_type="create",
                data_type="QuarantineDisposition",
                data=json.dumps(disposition),
            )
        )
    return RunTrace(
        id=trace_id,
        session_id=session_id,
        scope=scope,
        outcome="completed",
        started_at=started_at,
        spans=[AgentSpan(agent="pay", writes=writes)],
    )


def test_trace_store_quarantine_queue_projection_filters_and_actions(
    tmp_path: Path,
) -> None:
    store = TraceStore(str(tmp_path / "quarantine.db"))
    start = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    marker_id = "quarantine:pay:positive-amount:pay:1:1"
    # Older DB backfill path: seed traces with quarantine_backfilled missing.
    store._conn.execute("DELETE FROM trace_meta WHERE key = 'quarantine_backfilled'")
    store._conn.commit()
    asyncio.run(
        store.export(
            _marker_trace(
                trace_id="ask-1",
                scope="ws",
                session_id="s1",
                marker_id=marker_id,
                started_at=start,
            )
        )
    )
    asyncio.run(
        store.export(
            _marker_trace(
                trace_id="ask-2",
                scope="ws2",
                session_id="s2",
                marker_id="quarantine:other",
                owner="team:risk",
                started_at=start,
                disposition={
                    "marker_id": "quarantine:other",
                    "disposition": "acknowledged",
                    "actor": "risk-ops",
                    "reason": "seen",
                    "note": "",
                },
            )
        )
    )

    queue = asyncio.run(store.quarantine_queue(scope="ws"))
    assert queue["total"] == 1
    assert queue["stats"]["unresolved"] == 1
    item = queue["items"][0]
    assert item["id"] == marker_id
    assert item["owner"] == "team:payments"
    assert item["status"] == "unresolved"
    assert item["age_ms"] is not None
    assert item["asked_in_run_id"] == "ask-1"
    assert item["asked_agent"] == "pay"
    assert (
        asyncio.run(store.quarantine_queue(owner="team:risk"))["items"][0]["status"]
        == "acknowledged"
    )
    assert (
        asyncio.run(store.quarantine_queue(status="unresolved", scope="ws2"))["total"]
        == 0
    )
    assert [
        row["id"]
        for row in asyncio.run(store.quarantine_queue(status="acknowledged"))["items"]
    ] == ["quarantine:other"]
    assert [
        row["id"]
        for row in asyncio.run(store.quarantine_queue(q="team:payments"))["items"]
    ] == [marker_id]
    assert asyncio.run(store.quarantine_queue(min_age_ms=1_000_000))["total"] == 2

    # Operator disposition updates the projected review row; validation and
    # unknown markers are explicit errors/None.
    updated = asyncio.run(
        store.record_quarantine_disposition(
            marker_id,
            disposition="compensated",
            actor="team:ops",
            reason="refunded externally",
            note="ledger #42",
            scope="ws",
            session_id="s1",
        )
    )
    assert updated is not None
    assert updated["status"] == "compensated"
    assert updated["disposition_actor"] == "team:ops"
    assert updated["disposition_note"] == "ledger #42"
    assert (
        asyncio.run(store.quarantine_queue(status="unresolved", scope="ws"))["total"]
        == 0
    )
    resolved = asyncio.run(store.quarantine_queue(status="resolved", scope="ws"))
    assert [row["status"] for row in resolved["items"]] == ["compensated"]
    assert (
        asyncio.run(
            store.record_quarantine_disposition(
                "missing",
                disposition="released",
                actor="ops",
                reason="none",
            )
        )
        is None
    )
    with pytest.raises(ValueError, match="disposition must be one of"):
        asyncio.run(
            store.record_quarantine_disposition(
                marker_id,
                disposition="nonsense",
                actor="ops",
                reason="r",
            )
        )
    with pytest.raises(ValueError, match="actor must be non-empty"):
        asyncio.run(
            store.record_quarantine_disposition(
                marker_id,
                disposition="released",
                actor="",
                reason="r",
            )
        )
    with pytest.raises(ValueError, match="reason must be non-empty"):
        asyncio.run(
            store.record_quarantine_disposition(
                marker_id,
                disposition="released",
                actor="ops",
                reason="",
            )
        )
    store.close()


def test_quarantine_api_inbox_tab_and_cli(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.cli import main
    from reactifact.tracing.web import create_trace_router

    path = tmp_path / "api.db"
    store = TraceStore(str(path))
    start = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    marker_id = "quarantine:pay:positive-amount:pay:1:1"
    asyncio.run(
        store.export(
            _marker_trace(
                trace_id="ask-1",
                scope="ws",
                session_id="s1",
                marker_id=marker_id,
                started_at=start,
            )
        )
    )
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    listed = client.get("/api/quarantine")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["owner"] == "team:payments"
    assert client.get("/api/quarantine", params={"status": "bad"}).status_code == 422

    action = client.post(
        "/api/quarantine/disposition",
        json={
            "marker_id": marker_id,
            "disposition": "acknowledged",
            "actor": "ops",
            "reason": "triaged",
            "scope": "ws",
            "session_id": "s1",
        },
    )
    assert action.status_code == 200
    assert action.json()["status"] == "acknowledged"
    assert (
        client.get("/api/quarantine", params={"status": "unresolved"}).json()["total"]
        == 0
    )
    missing = client.post(
        "/api/quarantine/disposition",
        json={
            "marker_id": "missing",
            "disposition": "released",
            "actor": "ops",
            "reason": "none",
        },
    )
    assert missing.status_code == 404
    invalid = client.post(
        "/api/quarantine/disposition",
        json={
            "marker_id": marker_id,
            "disposition": "bogus",
            "actor": "ops",
            "reason": "r",
        },
    )
    assert invalid.status_code == 422

    page = client.get("/hitl")
    assert page.status_code == 200
    assert "HITL inbox" in page.text
    assert 'href="__BASE__/hitl?tab=quarantine"' in page.text or (
        "tab=quarantine" in page.text
    )
    qpage = client.get("/hitl", params={"tab": "quarantine"})
    assert qpage.status_code == 200
    assert "Quarantine queue" in qpage.text
    assert "/api/quarantine" in qpage.text
    assert "disp-submit" in qpage.text
    assert client.get("/quarantine").status_code == 200

    assert main(["quarantine", str(path), "--json"]) == 0
    cli_list = client.get("/api/quarantine", params={"status": "resolved"}).json()
    assert cli_list["total"] == 1
    store.close()

    # Reset the store to one unresolved marker for the CI gate and CLI action.
    store2 = TraceStore(str(tmp_path / "cli.db"))
    asyncio.run(
        store2.export(
            _marker_trace(
                trace_id="ask-cli",
                scope="ws",
                session_id="s1",
                marker_id=marker_id,
                started_at=start,
            )
        )
    )
    store2.close()
    cli_path = str(tmp_path / "cli.db")
    assert main(["quarantine", cli_path, "--fail-on-open"]) == 1
    assert (
        main(
            [
                "quarantine",
                cli_path,
                "--disposition",
                "acknowledged",
                "--marker",
                marker_id,
                "--actor",
                "ops",
                "--reason",
                "reviewed",
            ]
        )
        == 0
    )
    assert main(["quarantine", cli_path, "--fail-on-open"]) == 0
    assert main(["quarantine", cli_path, "--all", "--json"]) == 0
