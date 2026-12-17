"""`Chat(memory=ChatMemory(...))` — bounded multi-turn memory wired in
automatically: prune the raw thread and/or compact the commit history."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Chat
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact._step import Step, StepInvocation
from reactifact.chat import ChatMemory
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.consume import Consume
from reactifact.context import Context
from reactifact.recipes.conversation import (
    ConversationMessage,
    create_turn,
)
from reactifact.session import SessionStore

from tests._chat_helpers import make_chat


class _Echo(Step):
    artifact_type = ConversationMessage

    async def run(self, call: StepInvocation) -> None:
        trigger = call.trigger
        if trigger is not None and trigger.data.role == "user":
            call.effects.create(
                ConversationMessage(
                    role="assistant",
                    text=f"echo: {trigger.data.text}",
                    turn=trigger.data.turn,
                )
            )


def _echo_group():
    return Group(
        Group(
            "echo",
            steps=[_Echo()],
        ),
        on=[Consume(ConversationMessage)],
    )


def _reply(ctx: Context, msg_id: str) -> dict[str, str]:
    texts = [
        a.data.text
        for a in ctx.list_artifacts(ConversationMessage)
        if a.data.role == "assistant"
    ]
    return {"reply": texts[-1] if texts else ""}


def _assistant(**memory_kwargs) -> tuple[Chat, SessionStore]:
    store = SessionStore(InMemoryKVBackend())
    memory = (
        ChatMemory(message_type=ConversationMessage, **memory_kwargs)
        if memory_kwargs
        else None
    )
    assistant = make_chat(
        store=store,
        agents=[_echo_group()],
        user_message=ConversationMessage,
        reply=_reply,
        create_message=create_turn,
        memory=memory,
    )
    return assistant, store


def test_chat_memory_prunes_the_raw_thread():
    assistant, store = _assistant(keep=2)

    for i in range(5):
        assert asyncio.run(assistant.invoke(f"m{i}", session_id="s"))["reply"] == (
            f"echo: m{i}"
        )

    ctx = asyncio.run(store.open("s")).context
    assert len(ctx.list_artifacts(ConversationMessage)) <= 2


def test_chat_memory_compacts_the_commit_history():
    assistant, store = _assistant(compact_commits=2)

    for i in range(5):
        asyncio.run(assistant.invoke(f"m{i}", session_id="s"))

    ctx = asyncio.run(store.open("s")).context
    assert ctx.compacted_at > 0


def test_chat_memory_compaction_only_adds_no_message_group():
    assistant, _ = _assistant(compact_commits=1)

    assert assistant.memory_agents == []


def test_chat_memory_keep_requires_a_message_type():
    with pytest.raises(ValueError, match="message_type"):
        ChatMemory(keep=5)  # no message_type


def test_chat_memory_summarize_requires_a_summary_type():
    with pytest.raises(ValueError, match="summary_type"):
        _assistant(summarize=lambda resources, previous, stale: None)


def test_chat_memory_rejects_conflicting_message_fields():
    with pytest.raises(ValueError, match="not both"):
        ChatMemory(message_type=ConversationMessage, message_types=[], keep=2)


def test_chat_memory_rejects_bad_limits():
    with pytest.raises(ValueError, match="keep"):
        ChatMemory(message_type=ConversationMessage, keep=-1)
    with pytest.raises(ValueError, match="compact_commits"):
        ChatMemory(compact_commits=0)


def test_chat_memory_digest_defaults_to_a_text_summary_model():
    class Summary(BaseModel):
        text: str

    assistant, _ = _assistant(
        summarize=lambda resources, previous, stale: None, summary_type=Summary
    )

    agents = assistant.memory_agents
    assert len(agents) == 1


def test_chat_memory_digest_window_above_default_trigger():
    """A `keep` larger than the summarizer's default trigger (12) is valid.

    Regression: `window=keep` with the fixed `trigger=12` made
    `RollingDigestSummarizer` reject any `ChatMemory(keep=20, summarize=...)`.
    """

    class Summary(BaseModel):
        text: str

    assistant, _ = _assistant(
        summarize=lambda resources, previous, stale: None,
        summary_type=Summary,
        keep=20,
    )

    agents = assistant.memory_agents
    assert len(agents) == 1
    assert agents[0].steps[0].window == 20
    assert agents[0].steps[0].trigger >= 20


def test_chat_memory_digest_requires_build_without_a_text_field():
    class Summary(BaseModel):
        note: str

    with pytest.raises(ValueError, match="build_summary"):
        _assistant(
            summarize=lambda resources, previous, stale: None, summary_type=Summary
        )


class _UserMsg(BaseModel):
    text: str
    session_id: str = ""


class _BotMsg(BaseModel):
    text: str
    session_id: str = ""


class _Bot(Step):
    artifact_type = _BotMsg

    async def run(self, call: StepInvocation) -> None:
        trigger = call.trigger
        if trigger is not None and isinstance(trigger.data, _UserMsg):
            call.effects.create(
                _BotMsg(
                    text=f"echo: {trigger.data.text}",
                    session_id=trigger.data.session_id,
                )
            )


def _hetero_assistant(keep: int) -> tuple[Chat, SessionStore]:
    store = SessionStore(InMemoryKVBackend())
    assistant = make_chat(
        store=store,
        agents=[
            Group(
                Group(
                    "bot",
                    steps=[_Bot()],
                ),
                on=[Consume(_UserMsg)],
            )
        ],
        user_message=_UserMsg,
        reply=lambda ctx, msg_id: {"reply": "ok"},
        memory=ChatMemory(message_types=[_UserMsg, _BotMsg], keep=keep),
    )
    return assistant, store


def test_chat_memory_message_types_bounds_a_heterogeneous_thread():
    assistant, store = _hetero_assistant(keep=2)

    for i in range(5):
        asyncio.run(assistant.invoke(f"m{i}", session_id="s"))

    ctx = asyncio.run(store.open("s")).context
    total = len(ctx.list_artifacts(_UserMsg)) + len(ctx.list_artifacts(_BotMsg))
    assert total <= 2


def test_chat_memory_accepts_a_sequence_in_message_type():
    memory = ChatMemory(message_type=[_UserMsg, _BotMsg], keep=2)
    assert memory.resolved_message_types() == (_UserMsg, _BotMsg)


def test_chat_assistant_exposes_public_runtime_properties():
    assistant, _ = _assistant(keep=2)

    assert assistant.budget is None
    assert assistant.resources is not None
    assert assistant.turn_schedule is not None
    assert assistant.memory is not None
    assert assistant.memory_agents


def test_chat_describe_can_include_or_exclude_memory():
    pipeline = Pipeline(seed_type=ConversationMessage)
    pipeline.mount([_echo_group()])
    chat = Chat(
        pipeline=pipeline,
        reply=_reply,
        memory=ChatMemory(message_type=ConversationMessage, keep=2),
        store=SessionStore(InMemoryKVBackend()),
    )

    assert chat.memory_agents
    assert len(chat.effective_agents()) > len(chat.effective_agents(with_memory=False))
    assert len(chat.describe().agents) > len(chat.describe(with_memory=False).agents)


def test_chat_assistant_accepts_a_pipeline():
    pipeline = Pipeline(seed_type=ConversationMessage)
    pipeline.mount([_echo_group()])
    store = SessionStore(InMemoryKVBackend())
    assistant = make_chat(
        store=store,
        pipeline=pipeline,
        reply=_reply,
        create_message=create_turn,
    )

    assert asyncio.run(assistant.invoke("hi", session_id="p"))["reply"] == "echo: hi"
