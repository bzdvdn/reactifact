"""devops assistant assembly — definition → `Application` → `Chat`.

Both transports (`chat.py` console, `web.py` FastAPI) import from here, so the
domain hooks and the wiring live in one place and the entries only carry their
transport concerns.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv
from examples.devops.agents import FLOW
from examples.devops.guardrails import devops_guardrail_policy, screen
from examples.devops.models import ChatReply, UserMsg
from reactifact import (
    Application,
    Artifact,
    Budget,
    Chat,
    PendingQuestion,
    RunConfig,
    SessionStore,
)
from reactifact.chat import ChatMemory
from reactifact.providers import from_env
from reactifact.recipes import MemoryStore
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.resources import RuntimeResources
from reactifact.tracing import Tracer

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

FALLBACK_REPLY = "Failed to assemble the answer. Try rephrasing the question."

#: Guardrails for the running assistant (see examples/devops/guardrails.py).
GUARDRAILS = devops_guardrail_policy()

#: The pipeline's budget: one turn may run many tool steps.
BUDGET = Budget(max_runs=200, max_tool_calls=12)


def build_llm() -> Any | None:
    """Demo provider: OpenRouter, else a local OpenAI-compatible endpoint."""
    return from_env(max_tokens=2048)


def create_message(ctx: Any, text: str, session_id: str) -> str:
    """HITL enter hook: a pending question → resume, else a new message.

    Both kinds resume the same way: `clarify` (the agent needs a value) and
    `approve` (the agent wants to run a destructive tool). Takes the 3-arg
    shape so the session id is stamped on the `UserMsg`; the memory intent
    (`remember_report` → `PendingAction`) reads it from there instead of
    guessing from runtime state.
    """
    pending = ctx.pending_questions()
    if pending:
        question = pending[0]
        ctx.resume(question.id, text)
        qid = question.data.notes.get("query_id") or ""
        problem = ctx.get(qid)
        return getattr(problem.data, "query_id", "") if problem else ""

    # Guardrails run on *produced* artifacts; screen the raw input here so an
    # unsafe request is refused before it is routed (and before any agent runs).
    decision = screen(GUARDRAILS, ctx, text)
    if decision.action == "block":
        msg_id = f"refused:{uuid4().hex[:8]}"
        ctx.create(
            ChatReply(
                query_id=msg_id,
                text=f"Request refused by a guardrail ({decision.guardrail}): "
                f"{decision.reason}",
            ),
            id=f"reply:{msg_id}",
        )
        return msg_id
    message = (
        decision.data.model_copy(update={"session_id": session_id})
        if decision.action == "redact" and isinstance(decision.data, UserMsg)
        else UserMsg(text=text, session_id=session_id)
    )
    return str(ctx.create(message).id)


def _reply_for(ctx: Any, msg_id: str) -> Artifact[ChatReply] | None:
    replies = [r for r in ctx.list_artifacts(ChatReply) if r.data.query_id == msg_id]
    if not replies:
        pending = ctx.get(msg_id)
        if pending is not None and isinstance(pending.data, PendingQuestion):
            qid = str(pending.data.notes.get("query_id") or "")
            problem = ctx.get(qid) if qid else None
            original = getattr(getattr(problem, "data", None), "query_id", "")
            if original:
                replies = [
                    r
                    for r in ctx.list_artifacts(ChatReply)
                    if r.data.query_id == original
                ]
    return max(replies, key=lambda r: r.created_at) if replies else None


def terminal_reply(ctx: Any, msg_id: str) -> dict[str, Any]:
    """Terminal reply: any pending question → waiting:true, else the ChatReply."""
    waiting = ctx.pending_questions()
    if waiting:
        question = waiting[0]
        return {
            "reply": question.data.question,
            "waiting": True,
            "question": {
                "id": question.id,
                "kind": question.data.kind,
                "question": question.data.question,
                "schema": question.data.resolution_schema,
                "notes": dict(question.data.notes),
            },
        }
    reply = _reply_for(ctx, msg_id)
    return {"reply": reply.data.text if reply else FALLBACK_REPLY, "waiting": False}


#: The chat thread is two artifact types; `Transcript` merges them by role.
_TRANSCRIPT = Transcript(
    [
        MessageSpec(UserMsg, "user"),
        MessageSpec(ChatReply, "assistant"),
    ]
)


def session_state(ctx: Any) -> dict[str, Any]:
    return _TRANSCRIPT.state(ctx)


def build_application(
    *,
    resources: Callable[..., RuntimeResources],
    tracer: Tracer | None = None,
    workspace_id: str = "",
) -> Application:
    """The devops `Application` without a chat transport (workspaces, tools)."""
    return FLOW.compile(
        config=RunConfig(
            resources=resources,
            budget=BUDGET,
            tracer=tracer,
            workspace_id=workspace_id,
        ),
    )


def open_assistant(app: Application, *, store: SessionStore) -> Chat:
    """Open the devops `Chat` over an existing application."""
    return app.chat(
        store=store,
        reply=terminal_reply,
        session_state=session_state,
        create_message=create_message,
        status_kinds=("status", "agent", "tool"),
        # Memory indexing is an outbound side effect: the step commits an
        # intent, and the recipe's dispatcher writes it after the report commits.
        dispatcher=MemoryStore.dispatch,
        # Bound a long-lived session's commit history (artifacts untouched).
        memory=ChatMemory(compact_commits=500),
    )


def build_assistant(
    *,
    store: SessionStore,
    resources: Callable[..., RuntimeResources],
    tracer: Tracer | None = None,
    workspace_id: str = "",
) -> Chat:
    """Build `FLOW` and open its `Chat` with the devops hooks."""
    app = build_application(
        resources=resources, tracer=tracer, workspace_id=workspace_id
    )
    return open_assistant(app, store=store)
