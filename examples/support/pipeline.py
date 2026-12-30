"""Application assembly for Northstar Support.

The pipeline declares artifacts and wake contracts; `build_app` attaches the
services, budget and trace store. The same app runs as a CLI, a chat session or
the FastAPI transport in `web.py`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from reactifact import (
    Application,
    Budget,
    Chat,
    Expectation,
    ExpectationAction,
    ExpectationOp,
    Flow,
    PendingQuestion,
    RunConfig,
    RuntimeResources,
)
from reactifact.recipes import (
    ApprovalDecision,
    ApprovalState,
    add_approval_interpreter,
)
from reactifact.tracing import Tracer

from examples.support.models import Decision, Order, Policy, Question, Reply
from examples.support.services import OrderRepository, PolicyBook, RefundLedger
from examples.support.steps import (
    ask_or_answer,
    decide,
    finalize,
    lookup_order,
    pending_approval_state,
    retrieve_policy,
)

ROOT = Path(__file__).resolve().parent
DEFAULT_DATA = ROOT / "data"

#: Pre-registered expectations for the deterministic decision step. The model
#: class is resolved to its canonical `artifact_type_id`; the content-addressed
#: manifest is seeded into the Context and surfaced in
#: `AuditReport.expectation_manifests`.
SUPPORT_EXPECTATIONS: tuple[Expectation, ...] = (
    Expectation(
        id="refund-non-negative",
        description="a refund amount is never negative",
        artifact_type=Decision,
        field="amount",
        op=ExpectationOp.GE,
        value=0,
        message="refund amount must be non-negative",
    ),
    Expectation(
        id="refund-supported-currency",
        description="refund currency is one of the supported currencies",
        artifact_type=Decision,
        field="currency",
        op=ExpectationOp.IN,
        value=["USD", "EUR", "GBP"],
        message="refund currency must be USD, EUR or GBP",
    ),
)

FLOW = Flow(
    # The approval loop revisits PendingQuestion/ApprovalDecision once.
    allow_cycles=[PendingQuestion, ApprovalDecision],
    name="northstar-support",
)
_question = FLOW.input(Question)
_order_node = FLOW.node(
    lookup_order,
    name="lookup-order",
    provenance=None,
)
_policy_node = FLOW.node(
    retrieve_policy,
    name="retrieve-policy",
    provenance=None,
)
# One question fans out to two independent branches; `flow.join` below waits
# for both before `decide`.
_order_node, _policy_node = FLOW.fanout(_question, _order_node, _policy_node)
_order = _order_node.case(Order)
_reply_direct = _order_node.case(Reply)
_policy = _policy_node.case(Policy)
_order_join, _policy_join = FLOW.join(
    _order,
    _policy,
    key=lambda data: data.order_id,
    debounce=True,
)
_decision_node = FLOW.node(
    decide,
    inputs={"order": _order_join, "policy": _policy_join},
    name="decide",
    concurrency_limit=1,
    provenance=None,
    expectations=SUPPORT_EXPECTATIONS,
    on_expectation_violation=ExpectationAction.BLOCK,
)
_decision = _decision_node.case(Decision)
_reply_node = FLOW.node(
    ask_or_answer,
    inputs={
        "decision": _decision,
        "order": _order.readonly(),
        "policy": _policy.readonly(),
    },
    name="reply",
    provenance=None,
)
_pending = _reply_node.case(PendingQuestion)
_reply_auto = _reply_node.case(Reply)
_approval = add_approval_interpreter(
    FLOW,
    source=_pending.changed,
    name="interpret-approval",
)
_final = FLOW.node(
    finalize,
    inputs={
        "answer": _approval,
        "decision": _decision.readonly(),
        "order": _order.readonly(),
        "policy": _policy.readonly(),
    },
    name="finalize",
    provenance=None,
)
FLOW.output(_reply_direct)
FLOW.output(_reply_auto)
FLOW.output(_final)


def build_llm() -> Any | None:
    """Optional prose provider; without one the replies are deterministic."""
    from reactifact.providers import from_env

    return from_env(max_tokens=400)


def build_resources(
    *,
    llm: Any | None = None,
    data_dir: str | Path | None = None,
) -> RuntimeResources:
    data = Path(data_dir) if data_dir else DEFAULT_DATA
    resources = RuntimeResources(llm=llm)
    resources.register(OrderRepository, OrderRepository(data / "orders.json"))
    resources.register(PolicyBook, PolicyBook(data))
    resources.register(
        RefundLedger, RefundLedger(dsn=os.environ.get("SUPPORT_LEDGER_DSN"))
    )
    return resources


def build_app(
    *,
    llm: Any | None = None,
    data_dir: str | Path | None = None,
    trace_store: Any | None = None,
) -> Application:
    tracer = Tracer(store=trace_store) if trace_store is not None else None
    return FLOW.compile(
        config=RunConfig(
            resources=build_resources(llm=llm, data_dir=data_dir),
            budget=Budget(max_runs=50),
            tracer=tracer,
        )
    )


def seed_question(
    text: str,
    session_id: str = "",
    request: Mapping[str, Any] | None = None,
) -> Question:
    """Chat seed hook: parse ORD-… from the message into the typed artifact."""
    return Question(text=text, order_id=OrderRepository.order_id_in(text))


def terminal_reply(context: Any, msg_id: str) -> dict[str, Any]:
    """Project the turn into a chat payload, including a pending approval."""
    pending = [
        q
        for q in context.pending_questions()
        if q.data.kind == "approval" and not q.data.answered
    ]
    if pending:
        question = pending[0]
        state = pending_approval_state(context)
        payload: dict[str, Any] = {
            "reply": question.data.question,
            "waiting": True,
            "question": question.data.model_dump(mode="json"),
            "order_id": question.data.notes.get("order_id", ""),
            "amount": question.data.notes.get("amount", 0.0),
            "citations": question.data.notes.get("citations", []),
            "approval_state": state.value if state is not None else "",
            "stale": state is ApprovalState.STALE,
        }
        if state is not None:
            payload["reply"] = (
                "This approval request is no longer valid "
                f"({state.value}); please ask again."
            )
        return payload
    replies = [r for r in context.list_artifacts(Reply) if r.data.query_id == msg_id]
    if not replies:
        # A resumed PendingQuestion becomes the turn's msg_id, while the reply
        # still points at the original Question. The session context is scoped
        # to this conversation, so the latest reply is the right projection.
        replies = context.list_artifacts(Reply)
    if not replies:
        return {"reply": "No reply assembled.", "waiting": False}
    reply = max(replies, key=lambda item: item.created_at)
    return {
        "reply": reply.data.text,
        "waiting": False,
        "order_id": reply.data.order_id,
        "amount": reply.data.amount,
        "approved": reply.data.approved,
        "needs_approval": reply.data.needs_approval,
        "escalated": reply.data.escalated,
        "citations": reply.data.citations,
    }


def support_state(context: Any) -> dict[str, Any]:
    """Chat history for the UI: only the user question and the final reply."""
    messages: list[dict[str, Any]] = []
    for artifact in context.list_artifacts():
        data = artifact.data
        if isinstance(data, Question):
            messages.append({"role": "user", "text": data.text})
        elif isinstance(data, Reply):
            messages.append({"role": "assistant", "text": data.text})
    pending = context.latest_pending_question()
    waiting = bool(pending is not None and not pending.data.answered)
    pending_state = pending_approval_state(context) if waiting else None
    if pending is not None and waiting:
        messages.append({"role": "assistant", "text": pending.data.question})
    replies = context.list_artifacts(Reply)
    last = max(replies, key=lambda item: item.created_at) if replies else None
    return {
        "messages": messages,
        "last": (
            {
                "order_id": last.data.order_id,
                "text": last.data.text,
                "amount": last.data.amount,
                "approved": last.data.approved,
                "escalated": last.data.escalated,
                "citations": last.data.citations,
            }
            if last is not None
            else None
        ),
        "waiting": waiting,
        "approval_state": pending_state.value if pending_state is not None else "",
        "stale": pending_state is ApprovalState.STALE,
    }


def build_chat(
    *,
    store: Any,
    llm: Any | None = None,
    data_dir: str | Path | None = None,
    trace_store: Any | None = None,
) -> Chat:
    """Open the app as a sessionful chat with HITL resume enabled."""
    app = build_app(llm=llm, data_dir=data_dir, trace_store=trace_store)
    return app.chat(
        store=store,
        resume_pending=True,
        reply=terminal_reply,
        session_state=support_state,
        seed_factory=seed_question,
        # A short, typed terminal reply: no app-specific state dump in the chat.
        memory=None,
    )


__all__ = [
    "DEFAULT_DATA",
    "FLOW",
    "SUPPORT_EXPECTATIONS",
    "build_app",
    "build_chat",
    "build_llm",
    "build_resources",
    "seed_question",
    "support_state",
    "terminal_reply",
]
