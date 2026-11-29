"""Chat assembly: typed facade hooks and settings-driven wiring."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from reactifact import (
    Agent,
    Application,
    Binding,
    Chat,
    Consume,
    Pipeline,
    RunConfig,
    SessionStore,
)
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


def build_answer_agent(*, timeout: float | None = None) -> Binding:
    """The assistant's one agent, with an optional per-turn deadline."""
    return Binding(
        Agent("answer", steps=[answer], timeout=timeout),
        consumes=[Consume(UserQuery)],
        name="answer",
    )


#: The default agent (no deadline); `bootstrap.py` builds one with the setting.
AnswerAgent = build_answer_agent()


def session_state(ctx: Any) -> dict[str, Any]:
    return _TRANSCRIPT.state(ctx)


def make_reply(fallback: str) -> Callable[[Any, str], dict[str, Any]]:
    def reply(ctx: Any, message_id: str) -> dict[str, Any]:
        answers = [a for a in ctx.list_artifacts(Answer) if a.data.query_id == message_id]
        answer = max(answers, key=lambda a: a.created_at) if answers else None
        return {
            "reply": answer.data.text if answer is not None else fallback,
            "waiting": False,
        }

    return reply


def build_pipeline(agents: Sequence[Agent | Binding]) -> Pipeline:
    """The chat pipeline: seed/answer models plus the mounted agents."""
    return Pipeline(seed_type=UserQuery, answer_type=Answer).add([*agents])


def build_assistant(
    *,
    settings: Settings,
    store: SessionStore,
    agents: Sequence[Agent | Binding],
    config: RunConfig,
    memory: ChatMemory | None,
) -> Chat:
    app = Application(
        build_pipeline(agents),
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
    "AnswerAgent",
    "build_answer_agent",
    "build_assistant",
    "build_pipeline",
    "make_reply",
    "session_state",
]
