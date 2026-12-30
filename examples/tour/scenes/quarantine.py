"""Explicit quarantine markers, review queue and disposition."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import (
    Expectation,
    ExpectationAction,
    ExpectationOp,
    Flow,
    QuarantineDispositionKind,
    quarantine_markers,
    quarantine_queue_entries,
    record_quarantine_disposition,
)


class Request(BaseModel):
    amount: int


class Payment(BaseModel):
    amount: int


class Receipt(BaseModel):
    amount: int


EXPECTATION = Expectation(
    id="positive-amount",
    artifact_type=Payment,
    field="amount",
    op=ExpectationOp.GT,
    value=0,
    owner="team:payments",
    message="payment amount must be positive",
)


def pay(request: Request) -> Payment:
    return Payment(amount=request.amount)


def ship(payment: Payment) -> Receipt:
    return Receipt(amount=payment.amount)


flow = Flow(name="quarantine")
_request = flow.input(Request)
_pay = flow.node(
    pay,
    inputs={"request": _request},
    name="pay",
    expectations=[EXPECTATION],
    on_expectation_violation=ExpectationAction.QUARANTINE,
    provenance=None,
)
_ship = flow.node(
    ship,
    inputs={"payment": _pay},
    name="ship",
    quarantine_policy="skip",
    provenance=None,
)
flow.output(_ship)

FLOW = flow


async def run_quarantine_scene() -> dict[str, Any]:
    result = await FLOW.arun(Request(amount=-5), validate=False)
    markers = quarantine_markers(result.context)
    assert markers
    open_rows = quarantine_queue_entries(result.context)
    assert len(open_rows) == 1
    entry = open_rows[0]

    record_quarantine_disposition(
        result.context,
        entry.marker_id,
        disposition=QuarantineDispositionKind.ACKNOWLEDGED,
        actor="ops",
        reason="reviewed",
    )
    resolved = next(
        item
        for item in quarantine_queue_entries(result.context, include_resolved=True)
        if item.marker_id == entry.marker_id
    )
    return {
        "marker_count": len(markers),
        "receipts": len(result.context.list_artifacts(Receipt)),
        "owner": entry.owner,
        "status_before": entry.status.value,
        "status_after": resolved.status.value,
        "actor": resolved.actor,
        "reason": resolved.disposition_reason,
        "open_after": len(quarantine_queue_entries(result.context)),
    }
