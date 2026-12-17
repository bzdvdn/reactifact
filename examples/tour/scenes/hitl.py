"""Typed HITL: a question with a JSON Schema, resumed with a Pydantic model."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Context, Flow, Human


class RefundRequest(BaseModel):
    order_id: str
    amount: int


class Approval(BaseModel):
    approved: bool
    note: str = ""


class Decision(BaseModel):
    text: str


async def ask_approval(request: RefundRequest) -> Human[Approval]:
    return Human(
        f"Approve refund of {request.amount} for {request.order_id}?",
        kind="approval",
        notes={"order_id": request.order_id},
        id="approval:refund",
    )


async def publish(approval: Approval) -> Decision:
    state = "approved" if approval.approved else "rejected"
    return Decision(text=f"{state}: {approval.note}".strip())


flow = Flow(name="refunds")
_request = flow.input(RefundRequest)
_asked = flow.node(
    ask_approval,
    inputs={"request": _request},
    name="refunds",
    provenance=None,
)
_published = flow.node(
    publish,
    inputs={"approval": _asked.case(Approval)},
    name="refunds-publish",
    provenance=None,
)
flow.output(_published)

FLOW = flow


async def run_hitl() -> dict[str, Any]:
    context = Context()
    context.create(RefundRequest(order_id="A-17", amount=4200), id="refund:1")
    app = FLOW.compile(validate=False)
    runtime = app.runtime(context)

    await runtime.arun()
    question = context.latest_pending_question()
    assert question is not None

    # A human (or a Studio form) answers with the typed model.
    context.resume(question.id, Approval(approved=True, note="within policy"))
    await runtime.arun()

    final = context.latest(Decision)
    updated = context.get(question.id)
    return {
        "schema_present": bool(question.data.resolution_schema),
        "answered": updated.data.answered if updated is not None else False,
        "approved": updated.data.approved() if updated is not None else False,
        "note": (
            updated.data.resolution_data.get("note", "")
            if updated is not None and updated.data.resolution_data
            else ""
        ),
        "final": final.data.text if final is not None else None,
    }
