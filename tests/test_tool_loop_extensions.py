"""Canonical run_tool_loop extensions: streaming, guards, policies, bad args."""

from __future__ import annotations

import asyncio
import time
import warnings
from collections.abc import AsyncIterator
from typing import Any

import pytest
from reactifact import Budget, BudgetTracker, Context, RuntimeResources, tool
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    ToolCallDelta,
)
from reactifact.recipes import run_tool_loop
from reactifact.tools import (
    DeferredToolGroup,
    FinalAnswer,
    ObservationsFolded,
    ReasoningDelta,
    RoundEnded,
    RoundStarted,
    TextDelta,
    ToolCallDeltaEvent,
    ToolCallsReady,
    ToolCallStarted,
    ToolCatalog,
    ToolLoop,
    ToolLoopEvent,
    ToolResultReady,
)
from reactifact.tools.native import looks_like_tool_markup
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
    assert result.budget_source == "tool_calls"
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
    with pytest.raises(ValueError, match="max_tool_calls"):
        ToolLoop(max_tool_calls=-1)


def test_tool_loop_subclass_method_hooks_guard_and_history() -> None:
    class HookedLoop(ToolLoop):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.events: list[str] = []
            self.results: list[str] = []
            self.history_rounds: list[tuple[int, int]] = []

        async def on_event(self, event: ToolLoopEvent) -> None:
            self.events.append(event.kind)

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

        async def on_event(self, event: ToolLoopEvent) -> None:
            if isinstance(event, TextDelta):
                self.text_deltas.append(event.text)
            elif isinstance(event, ToolCallDeltaEvent):
                self.call_deltas.append(event.delta)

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


def test_explicit_max_tool_calls_overrides_budget_and_zero_skips_all() -> None:
    CALLS.clear()
    llm = _snapshot_llm(
        [
            _tool_call("1", "search", '{"q": "a"}'),
            _tool_call("2", "search", '{"q": "b"}'),
            _answer("done"),
        ]
    )
    ctx = Context(resources=RuntimeResources(llm=llm))
    ctx.resources.budget = Budget(max_tool_calls=1)
    loop = ToolLoop(
        system="s",
        user="u",
        tools=[search],
        max_tool_calls=2,
    )
    result = asyncio.run(loop.run(ctx))
    assert result.text == "done"
    assert CALLS == [("search", "a"), ("search", "b")]
    assert None not in result.tools_used

    CALLS.clear()
    llm_zero = _snapshot_llm(
        [_tool_call("1", "search", '{"q": "x"}'), _answer("forced")]
    )
    zero_ctx = Context(resources=RuntimeResources(llm=llm_zero))
    zero_loop = ToolLoop(
        system="s",
        user="u",
        tools=[search],
        max_tool_calls=0,
    )
    zero = asyncio.run(zero_loop.run(zero_ctx))
    assert CALLS == []
    assert zero.stop_reason == "budget"
    assert zero.budget_source == "tool_calls"
    assert zero.observations[0].error
    assert zero.text == "forced"


def test_tool_loop_events_carry_round_call_id_and_stream_context() -> None:
    CALLS.clear()
    events: list[tuple[str, dict[str, Any]]] = []

    class RecordingLoop(ToolLoop):
        async def on_event(self, event: ToolLoopEvent) -> None:
            events.append((event.kind, event.to_payload()))

    llm = StreamingLLM(
        [
            [
                LLMResponseChunk(
                    text="thinking",
                    tool_calls=[
                        ToolCallDelta(
                            index=0,
                            id="call-stream",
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
            [LLMResponseChunk(text="done", finish_reason="stop")],
        ]
    )
    loop = RecordingLoop(
        system="s",
        user="u",
        tools=[search],
        stream=True,
    )
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.text == "done"

    llm_deltas = [payload for name, payload in events if name == "llm_delta"]
    assert [(p["text"], p["round"]) for p in llm_deltas] == [
        ("thinking", 1),
        ("done", 2),
    ]
    call_deltas = [payload for name, payload in events if name == "tool_call_delta"]
    assert call_deltas[0]["round"] == 1
    assert call_deltas[0]["index"] == 0
    assert call_deltas[0]["call_id"] == "call-stream"
    assert call_deltas[1]["call_id"] == ""
    tool_call = next(p for name, p in events if name == "tool_call")
    assert tool_call["round"] == 1
    assert tool_call["call_id"] == "call-stream"
    assert tool_call["target_tool"] == ""
    tool_result = next(p for name, p in events if name == "tool_result")
    assert tool_result["round"] == 1
    assert tool_result["call_id"] == "call-stream"
    assert tool_result["target_tool"] == ""
    final = next(p for name, p in events if name == "final")
    assert final["stop_reason"] == "completed"
    assert final["budget_source"] is None


def test_tool_loop_events_expose_invoke_tool_target_tool() -> None:
    CALLS.clear()
    events: list[tuple[str, dict[str, Any]]] = []

    def on_event(name: str, payload: dict[str, Any]) -> None:
        events.append((name, payload))

    catalog = ToolCatalog(tools=[search], invoke=True, search=False)
    llm = _snapshot_llm(
        [
            _tool_call(
                "call-invoke",
                "invoke_tool",
                '{"name": "search", "arguments": {"q": "x"}}',
            ),
            _answer("done"),
        ]
    )
    from reactifact.recipes import run_tool_loop

    with pytest.warns(DeprecationWarning):
        result = asyncio.run(
            run_tool_loop(
                Context(resources=RuntimeResources(llm=llm)),
                system="s",
                user="u",
                tools=[],
                catalog=catalog,
                on_event=on_event,
            )
        )
    assert result.text == "done"
    call_payload = next(p for name, p in events if name == "tool_call")
    assert call_payload["tool"] == "invoke_tool"
    assert call_payload["target_tool"] == "search"
    assert call_payload["call_id"] == "call-invoke"
    assert call_payload["round"] == 1
    result_payload = next(p for name, p in events if name == "tool_result")
    assert result_payload["tool"] == "search"
    assert result_payload["target_tool"] == "search"
    assert result_payload["call_id"] == "call-invoke"
    assert result_payload["round"] == 1


def test_budget_source_distinguishes_tokens_cost_seconds_and_last_text() -> None:
    tokens_ctx = Context(resources=RuntimeResources(llm=_snapshot_llm([])))
    tokens_ctx.resources.budget = Budget(max_tokens=5)
    tokens_ctx.resources.budget_tracker = BudgetTracker()
    tokens_ctx.resources.budget_tracker.record(prompt_tokens=5, completion_tokens=0)
    tokens = asyncio.run(
        ToolLoop(
            system="s",
            user="u",
            tools=[search],
            final_answer_on_budget=False,
        ).run(tokens_ctx)
    )
    assert tokens.stop_reason == "budget"
    assert tokens.budget_source == "tokens"
    assert tokens.text == ""

    cost_ctx = Context(resources=RuntimeResources(llm=_snapshot_llm([])))
    cost_ctx.resources.budget = Budget(max_cost=0.01)
    cost_ctx.resources.budget_tracker = BudgetTracker()
    cost_ctx.resources.budget_tracker.record(
        prompt_tokens=0, completion_tokens=0, cost=0.02
    )
    cost = asyncio.run(
        ToolLoop(
            system="s",
            user="u",
            tools=[search],
            final_answer_on_budget=False,
        ).run(cost_ctx)
    )
    assert cost.stop_reason == "budget"
    assert cost.budget_source == "cost"

    seconds_ctx = Context(resources=RuntimeResources(llm=_snapshot_llm([])))
    seconds_ctx.resources.budget_deadline = time.monotonic() - 1
    seconds = asyncio.run(
        ToolLoop(
            system="s",
            user="u",
            tools=[search],
            final_answer_on_budget=False,
        ).run(seconds_ctx)
    )
    assert seconds.stop_reason == "budget"
    assert seconds.budget_source == "seconds"

    CALLS.clear()
    preview_body = {
        "choices": [
            {
                "message": {
                    "content": "preview text",
                    "tool_calls": [
                        {
                            "id": "1",
                            "type": "function",
                            "function": {
                                "name": "search",
                                "arguments": '{"q": "x"}',
                            },
                        }
                    ],
                }
            }
        ]
    }
    preview_llm = _snapshot_llm([preview_body])
    preview = asyncio.run(
        ToolLoop(
            system="s",
            user="u",
            tools=[search],
            max_tool_calls=0,
            final_answer_on_budget="last_text",
        ).run(Context(resources=RuntimeResources(llm=preview_llm)))
    )
    assert preview.text == "preview text"
    assert preview.last_assistant_text == "preview text"
    assert preview.stop_reason == "budget"
    assert preview.budget_source == "tool_calls"
    assert preview.error is None
    assert preview_llm.complete_calls == 1
    assert CALLS == []


DSML_ANSWER = (
    '<｜｜DSML｜｜calls><｜｜DSML｜｜invoke name="search">'
    '<｜｜DSML｜｜ parameter name="q" string="true">x</｜｜DSML｜｜ parameter>'
    "</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>"
)

TRUNCATED_DSML = (
    '["support://doc"]</｜｜DSML｜｜ parameter>\n'
    "</｜｜DSML｜｜ invoke>\n"
    "</｜｜DSML｜｜ calls>"
)


def test_forced_final_answer_filters_dsml_markup() -> None:
    CALLS.clear()
    llm = _snapshot_llm([_tool_call("1", "search", '{"q": "x"}'), _answer(DSML_ANSWER)])
    loop = ToolLoop(
        system="s",
        user="u",
        tools=[search],
        max_rounds=1,
    )
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.text == ""
    assert result.stop_reason == "max_rounds"
    assert result.last_assistant_text == ""
    assert not looks_like_tool_markup(result.text)

    CALLS.clear()
    no_context_llm = _snapshot_llm(
        [_tool_call("1", "search", '{"q": "x"}'), _answer(DSML_ANSWER)]
    )
    no_context = asyncio.run(
        ToolLoop(system="s", user="u", tools=[search], max_rounds=1).run(no_context_llm)
    )
    assert no_context.text == ""
    assert no_context.stop_reason == "max_rounds"


def test_forced_final_answer_uses_valid_fallback_and_rejects_markup_fallback() -> None:
    CALLS.clear()

    class SafeFallbackLoop(ToolLoop):
        async def fallback(
            self,
            context: Any,
            history: list[dict[str, Any]],
            text: str,
        ) -> str | None:
            del context, history, text
            return "safe answer"

    events: list[tuple[str, dict[str, Any]]] = []

    class RecordingSafeLoop(SafeFallbackLoop):
        async def on_event(self, event: ToolLoopEvent) -> None:
            events.append((event.kind, event.to_payload()))

    llm = _snapshot_llm([_tool_call("1", "search", '{"q": "x"}'), _answer(DSML_ANSWER)])
    loop = RecordingSafeLoop(
        system="s",
        user="u",
        tools=[search],
        max_rounds=1,
    )
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.text == "safe answer"
    assert result.stop_reason == "fallback"
    final = next(payload for name, payload in events if name == "final")
    assert final["text"] == "safe answer"
    assert final["fallback"] is True

    class MarkupFallbackLoop(ToolLoop):
        async def fallback(
            self,
            context: Any,
            history: list[dict[str, Any]],
            text: str,
        ) -> str | None:
            del context, history, text
            return DSML_ANSWER

    CALLS.clear()
    markup_llm = _snapshot_llm(
        [_tool_call("1", "search", '{"q": "x"}'), _answer(DSML_ANSWER)]
    )
    markup = asyncio.run(
        MarkupFallbackLoop(
            system="s",
            user="u",
            tools=[search],
            max_rounds=1,
        ).run(Context(resources=RuntimeResources(llm=markup_llm)))
    )
    assert markup.text == ""
    assert markup.stop_reason == "max_rounds"
    assert not looks_like_tool_markup(markup.text)


def test_finish_without_calls_filters_dsml_and_uses_valid_fallback() -> None:
    CALLS.clear()
    llm = _snapshot_llm([_answer(TRUNCATED_DSML)])
    result = asyncio.run(
        ToolLoop(system="s", user="u", tools=[search]).run(
            Context(resources=RuntimeResources(llm=llm))
        )
    )
    assert result.text == ""
    assert result.stop_reason == "completed"
    assert result.last_assistant_text == ""

    no_context_llm = _snapshot_llm([_answer(TRUNCATED_DSML)])
    no_context = asyncio.run(
        ToolLoop(system="s", user="u", tools=[search]).run(no_context_llm)
    )
    assert no_context.text == ""
    assert not looks_like_tool_markup(no_context.text)

    class EmptyFallbackLoop(ToolLoop):
        async def fallback(
            self,
            context: Any,
            history: list[dict[str, Any]],
            text: str,
        ) -> str | None:
            del context, history, text
            return "   "

    empty_llm = _snapshot_llm([_answer(TRUNCATED_DSML)])
    empty = asyncio.run(
        EmptyFallbackLoop(system="s", user="u", tools=[search]).run(
            Context(resources=RuntimeResources(llm=empty_llm))
        )
    )
    assert empty.text == ""

    class GoodFallbackLoop(ToolLoop):
        async def fallback(
            self,
            context: Any,
            history: list[dict[str, Any]],
            text: str,
        ) -> str | None:
            del context, history, text
            return "recovered answer"

    good_llm = _snapshot_llm([_answer(TRUNCATED_DSML)])
    good = asyncio.run(
        GoodFallbackLoop(system="s", user="u", tools=[search]).run(
            Context(resources=RuntimeResources(llm=good_llm))
        )
    )
    assert good.text == "recovered answer"
    assert good.stop_reason == "fallback"


def test_last_text_budget_mode_does_not_leak_markup_preview() -> None:
    CALLS.clear()
    body = {
        "choices": [
            {
                "message": {
                    "content": DSML_ANSWER,
                    "tool_calls": [
                        {
                            "id": "1",
                            "type": "function",
                            "function": {
                                "name": "search",
                                "arguments": '{"q": "x"}',
                            },
                        }
                    ],
                }
            }
        ]
    }
    llm = _snapshot_llm([body])
    result = asyncio.run(
        ToolLoop(
            system="s",
            user="u",
            tools=[search],
            max_tool_calls=0,
            final_answer_on_budget="last_text",
        ).run(Context(resources=RuntimeResources(llm=llm)))
    )
    assert result.text == ""
    assert result.last_assistant_text == ""
    assert result.stop_reason == "budget"
    assert result.budget_source == "tool_calls"


def test_tool_loop_typed_event_classes_and_serialization() -> None:
    CALLS.clear()
    seen: list[ToolLoopEvent] = []

    class TypedLoop(ToolLoop):
        async def on_event(self, event: ToolLoopEvent) -> None:
            seen.append(event)

    llm = _snapshot_llm(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": "checking",
                            "tool_calls": [
                                {
                                    "id": "call-typed",
                                    "type": "function",
                                    "function": {
                                        "name": "search",
                                        "arguments": '{"q": "x"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            _answer("done"),
        ]
    )
    loop = TypedLoop(
        system="s",
        user="u",
        tools=[search],
        keep_recent_observations=0,
    )
    result = asyncio.run(loop.run(Context(resources=RuntimeResources(llm=llm))))
    assert result.text == "done"

    kinds = [event.kind for event in seen]
    assert isinstance(seen[0], RoundStarted)
    assert isinstance(seen[1], RoundEnded)
    assert isinstance(
        next(e for e in seen if isinstance(e, ToolCallsReady)), ToolCallsReady
    )
    assert isinstance(
        next(e for e in seen if isinstance(e, ToolCallStarted)), ToolCallStarted
    )
    assert isinstance(
        next(e for e in seen if isinstance(e, ToolResultReady)), ToolResultReady
    )
    assert isinstance(
        next(e for e in seen if isinstance(e, ObservationsFolded)), ObservationsFolded
    )
    final = seen[-1]
    assert isinstance(final, FinalAnswer)
    assert kinds[0] == "round_start" and final.kind == "final"
    assert final.to_dict()["stop_reason"] == "completed"
    assert final.to_payload()["text"] == "done"
    assert final.progress_message == "final"

    tool_call = next(e for e in seen if isinstance(e, ToolCallStarted))
    assert tool_call.call_id == "call-typed"
    assert tool_call.tool == "search"
    assert tool_call.to_dict()["kind"] == "tool_call"
    assert tool_call.to_payload()["args"] == {"q": "x"}

    folded = next(e for e in seen if isinstance(e, ObservationsFolded))
    assert folded.tools == ["search"]
    assert folded.to_dict()["kind"] == "observations_folded"


def test_tool_loop_per_run_listener_and_iter_events() -> None:
    CALLS.clear()
    loop = ToolLoop(system="s", user="u", tools=[search])
    seen: list[ToolLoopEvent] = []
    llm = _snapshot_llm([_tool_call("1", "search", '{"q": "x"}'), _answer("done")])
    result = asyncio.run(
        loop.run(
            Context(resources=RuntimeResources(llm=llm)),
            on_event=seen.append,
        )
    )
    assert result.text == "done"
    assert isinstance(seen[0], RoundStarted)
    assert isinstance(seen[-1], FinalAnswer)

    async def collect() -> list[ToolLoopEvent]:
        llm2 = _snapshot_llm([_tool_call("2", "search", '{"q": "y"}'), _answer("iter")])
        return [
            event
            async for event in loop.iter_events(
                Context(resources=RuntimeResources(llm=llm2))
            )
        ]

    events = asyncio.run(collect())
    assert isinstance(events[0], RoundStarted)
    assert isinstance(events[-1], FinalAnswer)
    assert events[-1].text == "iter"
    assert any(isinstance(event, ToolCallStarted) for event in events)


async def _first_event(loop: ToolLoop) -> ToolLoopEvent:
    llm = _snapshot_llm([_answer("stop-early")])
    async for event in loop.iter_events(Context(resources=RuntimeResources(llm=llm))):
        return event
    raise AssertionError("no events")


def test_tool_loop_iter_events_early_break_cancels_run() -> None:
    first = asyncio.run(_first_event(ToolLoop(system="s", user="u", tools=[search])))
    assert isinstance(first, RoundStarted)


def test_tool_loop_reasoning_delta_event() -> None:
    llm = StreamingLLM(
        [
            [
                LLMResponseChunk(reasoning="plan "),
                LLMResponseChunk(reasoning="more"),
                LLMResponseChunk(text="answer", finish_reason="stop"),
            ]
        ]
    )
    seen: list[ToolLoopEvent] = []
    loop = ToolLoop(system="s", user="u", tools=[], stream=True)
    result = asyncio.run(
        loop.run(Context(resources=RuntimeResources(llm=llm)), on_event=seen.append)
    )
    assert result.text == "answer"
    reasoning = [event for event in seen if isinstance(event, ReasoningDelta)]
    assert [event.reasoning for event in reasoning] == ["plan ", "more"]
    assert reasoning[0].to_dict() == {
        "kind": "reasoning_delta",
        "reasoning": "plan ",
        "round": 1,
    }


def test_tool_use_native_forwards_legacy_and_typed_events() -> None:
    CALLS.clear()
    legacy: list[str] = []
    typed: list[ToolLoopEvent] = []
    llm = _snapshot_llm([_tool_call("1", "search", '{"q": "x"}'), _answer("done")])
    context = Context(resources=RuntimeResources(llm=llm))
    engine = ToolUse(
        "sys",
        [search],
        mode="native",
        on_event=lambda name, payload: legacy.append(name),
        on_typed_event=typed.append,
    )
    assert asyncio.run(engine._native_loop(context, "q")) == "done"
    assert legacy
    assert [event.kind for event in typed] == legacy
    assert isinstance(typed[-1], FinalAnswer)
