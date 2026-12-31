"""Runnable examples for the Reactifact 0.47 article.

    .venv/bin/python -m examples.article_047

Covers `flow.chain` / `flow.fanout` / `flow.join` wiring and the quarantine
marker -> owner queue -> disposition loop. Everything is offline and
deterministic (no LLM, no API key).
"""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import (
    Context,
    Expectation,
    ExpectationAction,
    ExpectationOp,
    Flow,
    QuarantineDispositionKind,
    quarantine_markers,
    quarantine_queue_entries,
    record_quarantine_disposition,
)


# 1. flow.chain + flow.fanout + join -----------------------------------------
class Request(BaseModel):
    text: str


class Draft(BaseModel):
    text: str


class Reviewed(BaseModel):
    text: str


class PolicyCheck(BaseModel):
    allowed: bool


class Metrics(BaseModel):
    length: int


class Answer(BaseModel):
    text: str


def draft(request: Request) -> Draft:
    return Draft(text=request.text.strip())


def review(draft: Draft) -> Reviewed:
    return Reviewed(text=draft.text.upper())


def check_policy(request: Request) -> PolicyCheck:
    return PolicyCheck(allowed="refund" in request.text.lower())


def measure(request: Request) -> Metrics:
    return Metrics(length=len(request.text))


def compose(reviewed: Reviewed, check: PolicyCheck, metrics: Metrics) -> Answer:
    return Answer(text=f"{reviewed.text}|allowed={check.allowed}|len={metrics.length}")


def chain_and_fanout_demo() -> str:
    flow = Flow("article-wiring")
    request = flow.input(Request)
    reviewed = flow.chain(request, draft, review)
    check, metrics = flow.fanout(request, check_policy, measure)
    reviewed_j, check_j, metrics_j = flow.join(
        reviewed.created,
        check.created,
        metrics.created,
        key=lambda _data: None,
    )
    answer = flow.node(
        compose,
        inputs={"reviewed": reviewed_j, "check": check_j, "metrics": metrics_j},
        name="compose",
    )
    flow.output(answer)

    context = Context()
    context.create(Request(text="refund 42"), id="request:1")
    app = flow.compile(validate=False)
    app.run_context(context)
    result = context.latest(Answer)
    assert result is not None
    return result.data.text


# 2. Quarantine: marker, owner, queue and disposition ------------------------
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
    return Payment(amount=int(request.text))


def ship(payment: Payment) -> Receipt:
    return Receipt(amount=payment.amount)


def quarantine_demo() -> dict[str, object]:
    flow = Flow("article-quarantine")
    request = flow.input(Request)
    payment = flow.node(
        pay,
        inputs={"request": request},
        name="pay",
        expectations=[EXPECTATION],
        on_expectation_violation=ExpectationAction.QUARANTINE,
        provenance=None,
    )
    receipt = flow.node(
        ship,
        inputs={"payment": payment},
        name="ship",
        quarantine_policy="skip",
        provenance=None,
    )
    flow.output(receipt)

    result = flow.run(Request(text="-5"))
    markers = quarantine_markers(result.context)
    entries = quarantine_queue_entries(result.context)
    assert markers and len(entries) == 1
    entry = entries[0]
    record_quarantine_disposition(
        result.context,
        entry.marker_id,
        disposition=QuarantineDispositionKind.ACKNOWLEDGED,
        actor="ops",
        reason="reviewed",
    )
    resolved = next(
        row
        for row in quarantine_queue_entries(result.context, include_resolved=True)
        if row.marker_id == entry.marker_id
    )
    return {
        "markers": len(markers),
        "receipts": len(result.context.list_artifacts(Receipt)),
        "owner": entry.owner,
        "status_before": entry.status.value,
        "status_after": resolved.status.value,
        "actor": resolved.actor,
    }


if __name__ == "__main__":
    print("chain/fanout:", chain_and_fanout_demo())
    print("quarantine:", quarantine_demo())
