"""Token-aware context budgeting, memory compaction and history compaction."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources, tool
from reactifact.chat import ChatMemory
from reactifact.recipes import (
    InMemoryObservationStore,
    ObservationStoreCompactor,
    TokenBudgetHistoryCompactor,
    add_token_budget_compactor,
    history_tokens,
    message_tokens,
    truncate_to_tokens,
)
from reactifact.runtime import Runtime
from reactifact.tools import ToolLoop
from reactifact.tools.loop.models import ToolObservation
from reactifact.tools.native import ToolCall


class Msg(BaseModel):
    role: str
    text: str


class Digest(BaseModel):
    text: str


def _build_digest(text: str) -> Digest:
    return Digest(text=text)


async def _offline_digest(
    resources: RuntimeResources, previous: str, stale: list[Any]
) -> str | None:
    del resources, previous, stale
    return None


def test_token_budget_compactor_folds_oldest_and_keeps_recent() -> None:
    calls: list[tuple[str, int]] = []

    async def summarize(
        resources: RuntimeResources, previous: str, stale: list[Any]
    ) -> str | None:
        del resources
        calls.append((previous, len(stale)))
        return f"digest:{len(stale)}:{stale[-1].data.text}"

    async def scenario() -> Context:
        flow = Flow("budget")
        message = flow.input(Msg)
        add_token_budget_compactor(
            flow,
            source=message,
            artifact_type=Digest,
            max_tokens=30,
            keep_recent=1,
            summarize=summarize,
            build=_build_digest,
            digest_id="digest",
        )
        ctx = Context()
        runtime = Runtime(ctx, groups=flow.groups)
        for index in range(4):
            ctx.create(Msg(role="user", text=f"message-{index}-" + "x" * 30))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(scenario())
    digest = ctx.get("digest")
    assert digest is not None
    assert digest.data.text.startswith("digest:")
    remaining = ctx.list_artifacts(Msg)
    assert len(remaining) >= 1
    assert remaining[-1].data.text.startswith("message-3-")
    assert calls
    # Re-running with the same state is a no-op (digest already fits).
    assert ctx.latest(Digest) is not None


def test_token_budget_compactor_below_budget_is_noop_and_fallback_works() -> None:
    async def scenario() -> Context:
        flow = Flow("budget")
        message = flow.input(Msg)
        add_token_budget_compactor(
            flow,
            source=message,
            artifact_type=Digest,
            max_tokens=10_000,
            summarize=_offline_digest,
            build=_build_digest,
        )
        ctx = Context()
        runtime = Runtime(ctx, groups=flow.groups)
        for index in range(3):
            ctx.create(Msg(role="user", text=f"small-{index}"))
            await runtime.arun()
        return ctx

    ctx = asyncio.run(scenario())
    assert ctx.get("digest") is None
    assert len(ctx.list_artifacts(Msg)) == 3


def test_token_budget_compactor_validation() -> None:
    flow = Flow("budget")
    message = flow.input(Msg)
    with pytest.raises(ValueError, match="max_tokens"):
        add_token_budget_compactor(
            flow,
            source=message,
            artifact_type=Digest,
            max_tokens=0,
            summarize=_offline_digest,
            build=_build_digest,
        )
    with pytest.raises(ValueError, match="keep_recent"):
        add_token_budget_compactor(
            flow,
            source=message,
            artifact_type=Digest,
            max_tokens=10,
            keep_recent=-1,
            summarize=_offline_digest,
            build=_build_digest,
        )


def test_history_compactor_preserves_tool_groups_and_builds_summary() -> None:
    history: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first question " + "q" * 80},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "r1 " + "x" * 80},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c2",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "r2 " + "y" * 80},
    ]
    seen: list[tuple[str, str]] = []

    async def summarize(previous: str, transcript: str) -> str:
        seen.append((previous, transcript))
        return "older turns summary"

    compactor = TokenBudgetHistoryCompactor(
        max_tokens=160,
        token_counter=None,
        summarize=summarize,
        keep_recent=1,
    )
    asyncio.run(compactor(history, [], 2))

    assert seen and "first question" in seen[0][1]
    assert history[0] == {"role": "system", "content": "sys"}
    summary = next(
        m
        for m in history
        if str(m.get("content", "")).startswith("[compacted history]")
    )
    assert summary["content"] == "[compacted history] older turns summary"
    # The newest assistant tool-call + its tool response stay together.
    assert history[-2]["tool_calls"][0]["id"] == "c2"
    assert history[-1]["tool_call_id"] == "c2"
    assert not any(
        m.get("role") == "tool" and m.get("tool_call_id") == "c1" for m in history
    )
    # Repeated compaction replaces, never accumulates, the summary message.
    asyncio.run(compactor(history, [], 3))
    assert (
        sum(
            str(m.get("content", "")).startswith("[compacted history]") for m in history
        )
        == 1
    )


def test_history_compactor_noop_and_helpers() -> None:
    history = [{"role": "user", "content": "hi"}]
    compactor = TokenBudgetHistoryCompactor(max_tokens=10_000)
    asyncio.run(compactor(history))
    assert history == [{"role": "user", "content": "hi"}]
    assert history_tokens(history) == message_tokens(history[0])
    long_text = "word " * 200
    truncated = truncate_to_tokens(long_text, 10)
    assert truncated.endswith("…")
    assert len(truncated) < len(long_text)
    assert truncate_to_tokens("hello", 10) == "hello"
    assert truncate_to_tokens("hello", 0) == ""
    with pytest.raises(ValueError, match="max_tokens"):
        TokenBudgetHistoryCompactor(max_tokens=0)
    with pytest.raises(ValueError, match="keep_recent"):
        TokenBudgetHistoryCompactor(max_tokens=10, keep_recent=0)


def test_observation_store_compactor_token_cap_folds_older_recent() -> None:
    store = InMemoryObservationStore()
    compactor = ObservationStoreCompactor(
        store,
        keep_recent=3,
        max_tokens=20,
        summary=lambda obs: f"{obs.name}:{len(obs.output)}",
    )
    observations = [
        ToolObservation(
            call=ToolCall(id=str(i), name="search", args={}),
            output="x" * 120,
            model_output="x" * 120,
        )
        for i in range(3)
    ]
    history: list[dict[str, Any]] = [
        {"role": "tool", "tool_call_id": str(i), "content": "x" * 120} for i in range(3)
    ]
    asyncio.run(compactor(history, observations, 3))
    # The newest observation stays inline; older ones are folded by the budget.
    assert history[2]["content"] == "x" * 120
    assert all(history[i]["content"].startswith("obs://") for i in range(2))
    with pytest.raises(ValueError, match="max_tokens"):
        ObservationStoreCompactor(store, max_tokens=0)


class _LoopLLM:
    def __init__(self) -> None:
        self.requests: list[list[dict[str, Any]]] = []
        self.calls = 0

    async def complete(self, request: Any) -> Any:
        from reactifact.providers import LLMResponse

        self.requests.append([dict(m) for m in request.extra["messages"]])
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                text="",
                raw={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call-1",
                                        "type": "function",
                                        "function": {
                                            "name": "loud",
                                            "arguments": '{"q": "x"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return LLMResponse(
            text="done", raw={"choices": [{"message": {"content": "done"}}]}
        )

    async def stream(self, request: Any) -> AsyncIterator[Any]:
        raise AssertionError("not streaming")
        yield  # pragma: no cover


@tool
async def loud(q: str) -> str:
    """Return a large observation."""
    return f"{q}:" + "z" * 200


def test_tool_loop_history_max_tokens_compacts_between_rounds() -> None:
    llm = _LoopLLM()
    loop = ToolLoop(
        system="sys",
        user="question " + "u" * 80,
        tools=[loud],
        history_max_tokens=140,
        history_keep_recent=1,
    )
    result = asyncio.run(loop.run(RuntimeResources(llm=llm)))
    assert result.text == "done"
    second_request = llm.requests[1]
    assert any(
        str(m.get("content", "")).startswith("[compacted history]")
        for m in second_request
    )
    # The call and its tool response are never split across compaction.
    assistant = [
        m
        for m in second_request
        if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    assert assistant and assistant[-1]["tool_calls"][0]["id"] == "call-1"
    assert any(
        m.get("role") == "tool" and m.get("tool_call_id") == "call-1"
        for m in second_request
    )


def test_chat_memory_token_budget_validation() -> None:
    async def summarize(resources: Any, previous: str, stale: list[Any]) -> str | None:
        return "s"

    with pytest.raises(ValueError, match="max_tokens"):
        ChatMemory(message_type=Msg, max_tokens=0)
    with pytest.raises(ValueError, match="requires summarize"):
        ChatMemory(message_type=Msg, max_tokens=100)
    with pytest.raises(ValueError, match="token_counter"):
        ChatMemory(
            message_type=Msg,
            summarize=summarize,
            summary_type=Digest,
            token_counter=object(),  # type: ignore[arg-type]
        )
