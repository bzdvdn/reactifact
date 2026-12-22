"""Canonical run_tool_loop extensions: streaming, guards, policies, bad args."""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import AsyncIterator
from typing import Any

import pytest
from reactifact import Budget, Context, RuntimeResources, tool
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
)
from reactifact.recipes import run_tool_loop
from reactifact.tools import DeferredToolGroup, ToolCatalog, ToolLoop
from reactifact.tools.use import ToolUse

CALLS: list[tuple[str, str]] = []


@tool
async def search(q: str) -> str:
    """Search docs."""
    CALLS.append(("search", q))
    return f"result:{q}"


@tool(destructive=True)
async def dangerous(q: str) -> str:
    """Do something destructive."""
    CALLS.append(("dangerous", q))
    return f"danger:{q}"


class StreamingLLM(LLMProvider):
    def __init__(self, scripts: list[list[LLMResponseChunk]]) -> None:
        self.scripts = [list(script) for script in scripts]
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError("stream=True must call stream()")

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.requests.append(request)
        for chunk in self.scripts.pop(0):
            yield chunk


def _snapshot_llm(bodies: list[dict[str, Any]]) -> Any:
    class SnapshotLLM(LLMProvider):
        def __init__(self) -> None:
            self.bodies = list(bodies)
            self.complete_calls = 0

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.complete_calls += 1
            body = (
                self.bodies.pop(0)
                if self.bodies
                else {"choices": [{"message": {"content": "done"}}]}
            )
            message = (body.get("choices") or [{}])[0].get("message", {})
            return LLMResponse(text=message.get("content") or "", raw=body)

        async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
            yield LLMResponseChunk(text="")

    return SnapshotLLM()


def _tool_call(call_id: str, name: str, args: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": args},
                        }
                    ],
                }
            }
        ]
    }


def _answer(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}}]}


def test_streaming_loop_forwards_text_and_tool_call_deltas() -> None:
    CALLS.clear()
    llm = StreamingLLM(
        [
            [
                LLMResponseChunk(
                    text="thinking ",
                    tool_calls=[
                        ToolCallDelta(
                            index=0,
                            id="call_1",
                            name="search",
                            arguments='{"q":',
                        )
                    ],
                ),
                LLMResponseChunk(
                    tool_calls=[ToolCallDelta(index=0, arguments='"x"}')],
                    finish_reason="tool_calls",
                    usage={"completion_tokens": 2},
                ),
            ],
            [
                LLMResponseChunk(text="answer", finish_reason="stop"),
            ],
        ]
    )
    text_deltas: list[str] = []
    call_deltas: list[ToolCallDelta] = []

    async def on_text(delta: str) -> None:
        text_deltas.append(delta)

    async def on_call(delta: ToolCallDelta) -> None:
        call_deltas.append(delta)

    result = asyncio.run(
        run_tool_loop(
            Context(resources=RuntimeResources(llm=llm)),
            system="s",
            user="u",
            tools=[search],
            stream=True,
            on_llm_delta=on_text,
            on_tool_call_delta=on_call,
        )
    )

    assert result.text == "answer"
    assert result.tools_used == ["search"]
    assert CALLS == [("search", "x")]
    assert text_deltas == ["thinking ", "answer"]
    assert [delta.name for delta in call_deltas] == ["search", None]
    assert [delta.arguments for delta in call_deltas] == ['{"q":', '"x"}']
    assert llm.requests[0].extra["messages"][0]["role"] == "system"
    assert llm.requests[0].extra["tools"][0]["function"]["name"] == "search"
    assert llm.requests[0].extra["messages"][2]["role"] == "assistant"


def test_tool_guard_can_block_calls_and_allow_others() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "1",
                                    "type": "function",
                                    "function": {
                                        "name": "search",
                                        "arguments": '{"q":"ok"}',
                                    },
                                },
                                {
                                    "id": "2",
                                    "type": "function",
                                    "function": {
                                        "name": "dangerous",
                                        "arguments": '{"q":"no"}',
                                    },
                                },
                            ],
                        }
                    }
                ]
            },
            _answer("done"),
        ]
    )

    async def guard(tool: Any, call: Any) -> str | None:
        if getattr(tool, "destructive", False):
            return f"approval required for {call.name}"
        return None

    result = asyncio.run(
        run_tool_loop(
            Context(resources=RuntimeResources(llm=llm)),
            system="s",
            user="u",
            tools=[search, dangerous],
            tool_guard=guard,
            parallel=False,
        )
    )

    assert result.text == "done"
    assert CALLS == [("search", "ok")]
    by_call = {obs.call.id: obs for obs in result.observations}
    assert by_call["1"].error == ""
    assert by_call["2"].error == "approval required for dangerous"
    assert by_call["2"].error_info is not None
    assert by_call["2"].error_info.code == "TOOL_BLOCKED"
    tool_messages = [m for m in result.messages if m["role"] == "tool"]
    assert "approval required for dangerous" in tool_messages[1]["content"]


def test_malformed_tool_arguments_return_bad_args_without_execution() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            _tool_call("1", "search", "{not-json"),
            _answer("done"),
        ]
    )
    result = asyncio.run(
        run_tool_loop(
            Context(resources=RuntimeResources(llm=llm)),
            system="s",
            user="u",
            tools=[search],
        )
    )

    assert result.text == "done"
    assert CALLS == []
    observation = result.observations[0]
    assert observation.error.startswith("invalid JSON arguments: ")
    assert "expected a JSON object" in observation.error
    assert observation.error_info is not None
    assert observation.error_info.code == "BAD_ARGS"
    tool_message = next(m for m in result.messages if m["role"] == "tool")
    assert "invalid JSON arguments" in tool_message["content"]


def test_history_policy_can_rewrite_history_between_rounds() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            _tool_call("1", "search", '{"q": "x"}'),
            _answer("done"),
        ]
    )
    seen: list[tuple[int, int, int]] = []

    async def policy(
        history: list[dict[str, Any]], observations: list[Any], round_no: int
    ) -> None:
        seen.append((round_no, len(history), len(observations)))
        history.append({"role": "user", "content": f"policy round {round_no}"})

    result = asyncio.run(
        run_tool_loop(
            Context(resources=RuntimeResources(llm=llm)),
            system="s",
            user="u",
            tools=[search],
            history_policy=policy,
            keep_recent_observations=None,
        )
    )

    assert result.text == "done"
    assert seen == [(1, 4, 1)]
    assert any(m.get("content") == "policy round 1" for m in result.messages)
    assert CALLS == [("search", "x")]


def test_final_answer_on_budget_false_skips_extra_provider_call() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            _tool_call("1", "search", '{"q": "a"}'),
            _tool_call("2", "search", '{"q": "b"}'),
            _answer("would-be-forced"),
        ]
    )
    ctx = Context(resources=RuntimeResources(llm=llm))
    ctx.resources.budget = Budget(max_tool_calls=1)

    result = asyncio.run(
        run_tool_loop(
            ctx,
            system="s",
            user="u",
            tools=[search],
            final_answer_on_budget=False,
        )
    )

    assert result.stop_reason == "budget"
    assert result.text == ""
    assert result.error == "budget exhausted before final answer"
    assert llm.complete_calls == 2  # no extra forced-answer call
    assert CALLS == [("search", "a")]


def test_tool_loop_class_is_reusable_and_accepts_per_run_user() -> None:
    CALLS.clear()
    loop = ToolLoop(system="s", tools=[search], max_rounds=3)

    llm1 = _snapshot_llm([_answer("one")])
    llm2 = _snapshot_llm([_answer("two")])
    ctx1 = Context(resources=RuntimeResources(llm=llm1))
    ctx2 = Context(resources=RuntimeResources(llm=llm2))

    result1 = asyncio.run(loop.run(ctx1, user="first question"))
    result2 = asyncio.run(loop.run(ctx2, user="second question"))

    assert result1.text == "one" and result2.text == "two"
    assert result1.messages[1]["content"] == "first question"
    assert result2.messages[1]["content"] == "second question"
    assert result1.observations == [] and result2.observations == []
    assert llm1.complete_calls == 1 and llm2.complete_calls == 1


def test_tool_loop_class_accepts_prepared_messages_and_source_in_constructor() -> None:
    CALLS.clear()
    llm = _snapshot_llm([_tool_call("1", "search", '{"q":"x"}'), _answer("ok")])
    ctx = Context(resources=RuntimeResources(llm=llm))
    loop = ToolLoop(ctx, tools=[search], max_rounds=3)
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "prepared"},
    ]

    result = asyncio.run(loop.run(messages=history))

    assert result.text == "ok"
    assert result.messages[:2] == history
    assert CALLS == [("search", "x")]


def test_tool_loop_class_validates_configuration_in_init() -> None:
    group = DeferredToolGroup(
        group_id="g",
        display_name="G",
        description="g",
        tool_names=["search"],
        loader=lambda: [search],
    )
    with pytest.raises(ValueError, match="catalog= or deferred_tool_groups="):
        ToolLoop(catalog=ToolCatalog(), deferred_tool_groups=[group])
    with pytest.raises(ValueError, match="keep_recent_observations"):
        ToolLoop(keep_recent_observations=-1)
    with pytest.raises(ValueError, match="tool_retry_attempts"):
        ToolLoop(tool_retry_attempts=0)


def test_tool_loop_subclass_method_hooks_guard_and_history() -> None:
    class HookedLoop(ToolLoop):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.events: list[str] = []
            self.results: list[str] = []
            self.history_rounds: list[tuple[int, int]] = []

        async def on_event(self, name: str, payload: dict[str, Any]) -> None:
            self.events.append(name)

        async def on_tool_result(self, observation: Any) -> None:
            self.results.append(observation.name)

        async def guard_tool(self, tool: Any, call: Any) -> str | None:
            if getattr(tool, "destructive", False):
                return "blocked by subclass"
            return None

        async def compact_history(
            self, history: list[dict[str, Any]], observations: list[Any], round_no: int
        ) -> None:
            self.history_rounds.append((round_no, len(observations)))
            history.append({"role": "user", "content": "from-compact-history"})

    CALLS.clear()
    llm = _snapshot_llm(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "1",
                                    "type": "function",
                                    "function": {
                                        "name": "search",
                                        "arguments": '{"q":"ok"}',
                                    },
                                },
                                {
                                    "id": "2",
                                    "type": "function",
                                    "function": {
                                        "name": "dangerous",
                                        "arguments": '{"q":"no"}',
                                    },
                                },
                            ],
                        }
                    }
                ]
            },
            _answer("done"),
        ]
    )
    loop = HookedLoop(system="s", user="u", tools=[search, dangerous], parallel=False)
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))

    assert result.text == "done"
    assert CALLS == [("search", "ok")]
    assert loop.results == ["search", "dangerous"]
    assert loop.events[0] == "round_start"
    assert loop.events[-1] == "final"
    assert "tool_result" in loop.events
    assert loop.history_rounds == [(1, 2)]
    assert any(
        message.get("content") == "from-compact-history" for message in result.messages
    )
    blocked = next(obs for obs in result.observations if obs.call.id == "2")
    assert blocked.error == "blocked by subclass"
    assert blocked.error_info is not None
    assert blocked.error_info.code == "TOOL_BLOCKED"


def test_tool_loop_subclass_stream_delta_hooks_and_summary() -> None:
    class StreamLoop(ToolLoop):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.text_deltas: list[str] = []
            self.call_deltas: list[ToolCallDelta] = []

        async def on_event(self, name: str, payload: dict[str, Any]) -> None:
            if name == "llm_delta":
                self.text_deltas.append(str(payload["text"]))
            elif name == "tool_call_delta":
                self.call_deltas.append(payload["delta"])

        def summarize_observation(self, observation: Any) -> str:
            return f"SUM:{observation.name}"

    CALLS.clear()
    llm = StreamingLLM(
        [
            [
                LLMResponseChunk(
                    text="thinking ",
                    tool_calls=[
                        ToolCallDelta(
                            index=0,
                            id="call_1",
                            name="search",
                            arguments='{"q":',
                        )
                    ],
                ),
                LLMResponseChunk(
                    tool_calls=[ToolCallDelta(index=0, arguments='"x"}')],
                    finish_reason="tool_calls",
                ),
            ],
            [LLMResponseChunk(text="answer", finish_reason="stop")],
        ]
    )
    loop = StreamLoop(
        system="s",
        user="u",
        tools=[search],
        stream=True,
        keep_recent_observations=0,
    )
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))

    assert result.text == "answer"
    assert loop.text_deltas == ["thinking ", "answer"]
    assert [delta.name for delta in loop.call_deltas] == ["search", None]
    tool_message = next(m for m in result.messages if m["role"] == "tool")
    assert "SUM:search" in tool_message["content"]


def test_tool_loop_subclass_fallback_and_redaction_methods() -> None:
    class CustomLoop(ToolLoop):
        async def fallback(
            self,
            context: Any,
            history: list[dict[str, Any]],
            text: str,
        ) -> str | None:
            return "fallback-sub"

        def redact_output(self, context: Any, call: Any, text: str) -> str | None:
            return f"R:{text}"

    CALLS.clear()
    llm = _snapshot_llm([_tool_call("1", "search", '{"q":"x"}'), _answer("done")])
    loop = CustomLoop(system="s", user="u", tools=[search])
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.observations[0].output.startswith("R:")
    tool_message = next(m for m in result.messages if m["role"] == "tool")
    assert tool_message["content"].startswith("R:")

    fallback_llm = _snapshot_llm([_answer("<|tool_calls|>garbage")])
    fallback_loop = CustomLoop(system="s", user="u", tools=[search])
    fallback_result = asyncio.run(
        fallback_loop.run(Context(resources=RuntimeResources(llm=fallback_llm)))
    )
    assert fallback_result.text == "fallback-sub"
    assert fallback_result.stop_reason == "fallback"


def test_run_tool_loop_warns_deprecated_and_maps_callbacks() -> None:
    CALLS.clear()
    seen: list[Any] = []
    llm = _snapshot_llm([_tool_call("1", "search", '{"q":"x"}'), _answer("done")])
    with pytest.warns(DeprecationWarning, match="run_tool_loop"):
        result = asyncio.run(
            run_tool_loop(
                Context(resources=RuntimeResources(llm=llm)),
                system="s",
                user="u",
                tools=[search],
                on_tool_result=seen.append,
            )
        )
    assert result.text == "done"
    assert [obs.name for obs in seen] == ["search"]


def test_tool_loop_parses_textual_tool_calls_by_default() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            _answer(
                '<tool_call>{"name": "search", "arguments": {"q": "x"}}</tool_call>'
            ),
            _answer("done"),
        ]
    )
    loop = ToolLoop(system="s", user="u", tools=[search])
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.text == "done"
    assert CALLS == [("search", "x")]


def test_tool_use_native_uses_tool_loop_directly_without_deprecation() -> None:
    @tool
    async def secret_tool(q: str) -> str:
        """Return a secret value."""
        return f"secret:{q}"

    class CaptureLLM(LLMProvider):
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.requests.append(request)
            if len(self.requests) == 1:
                body = _tool_call("1", "secret_tool", '{"q":"x"}')
                return LLMResponse(text="", raw=body)
            body = _answer("done")
            return LLMResponse(text="done", raw=body)

        async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
            yield LLMResponseChunk(text="")

    events: list[str] = []

    def redact(ctx: Any, name: str, args: dict[str, Any], text: str) -> str:
        del ctx, name, args
        return text.replace("secret", "***")

    llm = CaptureLLM()
    engine = ToolUse(
        "s",
        [secret_tool],
        mode="native",
        on_event=lambda name, payload: events.append(name),
        tool_output_redactor=redact,
    )
    ctx = Context(resources=RuntimeResources(llm=llm))
    assert isinstance(engine._native_tool_loop(ctx, "goal"), ToolLoop)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = asyncio.run(engine._native_loop(ctx, "goal"))

    assert out == "done"
    assert not [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert "round_start" in events and events[-1] == "final"
    tool_messages = [
        message
        for request in llm.requests[1:]
        for message in request.extra.get("messages", [])
        if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "secret" not in tool_messages[0]["content"]
    assert "***:x" in tool_messages[0]["content"]
