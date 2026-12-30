"""`flow.chain` + `flow.fanout` + `flow.join` wiring sugar."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Context, Flow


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


flow = Flow(name="wiring")
_request = flow.input(Request)
# Linear path: Request -> Draft -> Reviewed.
_reviewed = flow.chain(_request, draft, review)
# Parallel branches from the same Request.
_check, _metrics = flow.fanout(_request, check_policy, measure)
# Correlate all three; key=None means one group for the turn.
_reviewed_j, _check_j, _metrics_j = flow.join(
    _reviewed.created,
    _check.created,
    _metrics.created,
    key=lambda _data: None,
)
_answer = flow.node(
    compose,
    inputs={"reviewed": _reviewed_j, "check": _check_j, "metrics": _metrics_j},
    name="compose",
    provenance=None,
)
flow.output(_answer)

FLOW = flow


async def run_flow_wiring() -> dict[str, Any]:
    context = Context()
    context.create(Request(text="refund 42"), id="request:1")
    app = FLOW.compile(validate=False)
    await app.runtime(context).arun()

    answer = context.latest(Answer)
    reviewed = context.latest(Reviewed)
    check = context.latest(PolicyCheck)
    metrics = context.latest(Metrics)
    assert answer is not None
    assert reviewed is not None and check is not None and metrics is not None
    return {
        "chain": ["draft", "review"],
        "fanout": ["check_policy", "measure"],
        "groups": [group.name for group in FLOW.groups],
        "reviewed": reviewed.data.text,
        "allowed": check.data.allowed,
        "length": metrics.data.length,
        "answer": answer.data.text,
    }
