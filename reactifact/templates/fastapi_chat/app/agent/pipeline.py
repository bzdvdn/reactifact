"""Chat assembly: one answer pipeline, then the settings-driven Chat facade."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from reactifact import Chat, Flow, RunConfig, SessionStore
from reactifact.chat import ChatMemory
from reactifact.recipes.conversation import MessageSpec, Transcript

from app.agent.resources import build_resources
from app.agent.steps import answer
from app.config import Settings
from app.models import Answer, UserQuery

_TRANSCRIPT = Transcript(
    [
        MessageSpec(UserQuery, "user"),
        MessageSpec(Answer, "assistant"),
    ]
)


def build_flow(*, timeout: float | None = None) -> Flow:
    """The chat definition: seed/answer models plus the answer node."""
    flow = Flow(name="chat")
    query = flow.input(UserQuery)
    answer_node = flow.node(
        answer,
        inputs={"query": query},
        name="answer",
        timeout=timeout,
    )
    flow.output(answer_node)
    return flow


#: The settings-independent definition; CLI `contracts`/`validate` can load it.
flow = build_flow()


def session_state(ctx: Any) -> dict[str, Any]:
    return _TRANSCRIPT.state(ctx)


def make_reply(fallback: str) -> Callable[[Any, str], dict[str, Any]]:
    def reply(ctx: Any, message_id: str) -> dict[str, Any]:
        answers = [
            a for a in ctx.list_artifacts(Answer) if a.data.query_id == message_id
        ]
        answer = max(answers, key=lambda a: a.created_at) if answers else None
        return {
            "reply": answer.data.text if answer is not None else fallback,
            "waiting": False,
        }

    return reply


def build_assistant(
    *,
    settings: Settings,
    store: SessionStore,
    definition: Flow,
    config: RunConfig,
    memory: ChatMemory | None,
) -> Chat:
    app = definition.compile(
        config=replace(
            config,
            resources=lambda ctx: build_resources(settings, ctx.request),
        ),
    )
    return app.chat(
        store=store,
        reply=make_reply(settings.fallback_reply),
        session_state=session_state,
        memory=memory,
        session_save_policy=settings.chat_session_save_policy,
        fallback_reply=settings.fallback_reply,
    )


__all__ = [
    "build_assistant",
    "build_flow",
    "flow",
    "make_reply",
    "session_state",
]
