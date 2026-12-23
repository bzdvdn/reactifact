"""Deprecated `run_tool_loop` compatibility layer over core `ToolLoop`."""

from __future__ import annotations

import inspect
import warnings
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

from ..context import Context
from ..providers import LLMProvider, LLMResponse, ToolCallDelta
from ..resources import RuntimeResources
from ..tools import Tool
from ..tools.catalog import DeferredToolGroup, ToolCatalog, ToolSelector
from ..tools.loop import (
    TextDelta,
    ToolCallDeltaEvent,
    ToolCallsReady,
    ToolLoop,
    ToolLoopEvent,
)
from ..tools.loop.models import (
    BudgetSource,
    HistoryPolicy,
    OnToolLoopEvent,
    ToolGuard,
    ToolLoopResult,
    ToolLoopStopReason,
    ToolObservation,
)
from ..tools.native import ToolCall, parse_tool_calls
from ..tools.policy import ToolPolicy


async def _maybe_call(callback: Callable[..., Any] | None, *args: Any) -> Any:
    if callback is None:
        return None
    result = callback(*args)
    if inspect.isawaitable(result):
        result = await result
    return result


class _CallbackToolLoop(ToolLoop):
    """Adapts the deprecated callback kwargs of `run_tool_loop` to methods."""

    _cb_tool_guard: ToolGuard | None = None
    _cb_history_policy: HistoryPolicy | None = None
    _cb_on_llm_delta: Callable[[str], Any] | None = None
    _cb_on_tool_call_delta: Callable[[ToolCallDelta], Any] | None = None
    _cb_summarize_observation: Callable[[ToolObservation], str] | None = None
    _cb_redact_output: Callable[[Context, ToolCall, str], str] | None = None
    _cb_parse_calls: Callable[[LLMResponse], list[ToolCall]] | None = None
    _cb_fallback: (
        Callable[[Context, list[dict[str, Any]], str], Awaitable[str | None]] | None
    ) = None
    _cb_on_tool_calls: Callable[[list[ToolCall]], Any] | None = None
    _cb_on_tool_result: Callable[[ToolObservation], Any] | None = None
    _cb_on_event: OnToolLoopEvent | None = None

    def _bind_callbacks(
        self,
        *,
        tool_guard: ToolGuard | None = None,
        history_policy: HistoryPolicy | None = None,
        on_llm_delta: Callable[[str], Any] | None = None,
        on_tool_call_delta: Callable[[ToolCallDelta], Any] | None = None,
        summarize_observation: Callable[[ToolObservation], str] | None = None,
        redact_output: Callable[[Context, ToolCall, str], str] | None = None,
        parse_calls: Callable[[LLMResponse], list[ToolCall]] | None = None,
        fallback: Callable[[Context, list[dict[str, Any]], str], Awaitable[str | None]]
        | None = None,
        on_tool_calls: Callable[[list[ToolCall]], Any] | None = None,
        on_tool_result: Callable[[ToolObservation], Any] | None = None,
        on_event: OnToolLoopEvent | None = None,
    ) -> None:
        self._cb_tool_guard = tool_guard
        self._cb_history_policy = history_policy
        self._cb_on_llm_delta = on_llm_delta
        self._cb_on_tool_call_delta = on_tool_call_delta
        self._cb_summarize_observation = summarize_observation
        self._cb_redact_output = redact_output
        self._cb_parse_calls = parse_calls
        self._cb_fallback = fallback
        self._cb_on_tool_calls = on_tool_calls
        self._cb_on_tool_result = on_tool_result
        self._cb_on_event = on_event

    async def on_event(self, event: ToolLoopEvent) -> None:
        if isinstance(event, ToolCallsReady):
            await _maybe_call(self._cb_on_tool_calls, event.calls)
            return
        if isinstance(event, TextDelta):
            await _maybe_call(self._cb_on_llm_delta, event.text)
            return
        if isinstance(event, ToolCallDeltaEvent):
            await _maybe_call(self._cb_on_tool_call_delta, event.delta)
            return
        await _maybe_call(self._cb_on_event, event.kind, event.to_payload())

    async def on_tool_result(self, observation: ToolObservation) -> None:
        await _maybe_call(self._cb_on_tool_result, observation)

    async def guard_tool(self, tool: Tool, call: ToolCall) -> str | None:
        result = await _maybe_call(self._cb_tool_guard, tool, call)
        return result if result is None else str(result)

    async def compact_history(
        self,
        history: list[dict[str, Any]],
        observations: list[ToolObservation],
        round_no: int,
    ) -> None:
        await _maybe_call(self._cb_history_policy, history, observations, round_no)

    def summarize_observation(self, observation: ToolObservation) -> str:
        if self._cb_summarize_observation is None:
            return super().summarize_observation(observation)
        return self._cb_summarize_observation(observation)

    def _parse_calls(self, response: LLMResponse) -> list[ToolCall]:
        if self._cb_parse_calls is None:
            # Preserve the pre-0.45 function default (native-only parsing).
            return parse_tool_calls(response)
        return self._cb_parse_calls(response)

    async def fallback(
        self,
        context: Context,
        history: list[dict[str, Any]],
        text: str,
    ) -> str | None:
        result = await _maybe_call(self._cb_fallback, context, history, text)
        return result if result is None else str(result)

    def redact_output(self, context: Context, call: ToolCall, text: str) -> str | None:
        if self._cb_redact_output is None:
            return None
        return self._cb_redact_output(context, call, text)


async def run_tool_loop(
    source: Context | RuntimeResources | LLMProvider | None,
    *,
    system: str | None = None,
    user: str | None = None,
    messages: Sequence[dict[str, Any]] | None = None,
    tools: Sequence[Tool] | dict[str, Tool] = (),
    deferred_tool_groups: Sequence[DeferredToolGroup] = (),
    catalog: ToolCatalog | None = None,
    tool_selector: ToolSelector | None = None,
    tool_guard: ToolGuard | None = None,
    history_policy: HistoryPolicy | None = None,
    stream: bool = False,
    on_llm_delta: Callable[[str], Any] | None = None,
    on_tool_call_delta: Callable[[ToolCallDelta], Any] | None = None,
    max_rounds: int = 6,
    max_tool_calls: int | None = None,
    parallel: bool = True,
    final_answer_on_budget: bool | Literal["last_text"] = True,
    mandatory: str | Sequence[str] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    max_observation_chars: int | None = None,
    keep_recent_observations: int | None = None,
    summarize_observation: Callable[[ToolObservation], str] | None = None,
    redact_tool_outputs: bool = False,
    redact_output: Callable[[Context, ToolCall, str], str] | None = None,
    tool_policy: ToolPolicy | None = None,
    retry_tool_errors: bool = False,
    tool_retry_attempts: int = 2,
    tool_retry_delay: float = 0.5,
    parse_calls: Callable[[LLMResponse], list[ToolCall]] | None = None,
    fallback: Callable[[Context, list[dict[str, Any]], str], Awaitable[str | None]]
    | None = None,
    on_tool_calls: Callable[[list[ToolCall]], Any] | None = None,
    on_tool_result: Callable[[ToolObservation], Any] | None = None,
    on_event: OnToolLoopEvent | None = None,
    resources: RuntimeResources | None = None,
) -> ToolLoopResult:
    """Deprecated: use `ToolLoop(...).run(...)` instead.

    Kept as a compatibility wrapper for the pre-class API; it adapts every
    callback/policy kwarg to the corresponding overridable `ToolLoop` method.
    """
    warnings.warn(
        "run_tool_loop() is deprecated; construct ToolLoop(...) and call "
        "await loop.run(...) instead",
        DeprecationWarning,
        stacklevel=2,
    )
    if redact_output is not None and not isinstance(source, Context):
        raise ValueError("run_tool_loop: redact_output requires a Context source")
    if fallback is not None and not isinstance(source, Context):
        raise ValueError("run_tool_loop: fallback requires a Context source")
    loop = _CallbackToolLoop(
        source=source,
        system=system,
        user=user,
        messages=messages,
        tools=tools,
        deferred_tool_groups=deferred_tool_groups,
        catalog=catalog,
        tool_selector=tool_selector,
        stream=stream,
        max_rounds=max_rounds,
        max_tool_calls=max_tool_calls,
        parallel=parallel,
        final_answer_on_budget=final_answer_on_budget,
        mandatory=mandatory,
        temperature=temperature,
        max_tokens=max_tokens,
        max_observation_chars=max_observation_chars,
        keep_recent_observations=keep_recent_observations,
        redact_tool_outputs=redact_tool_outputs,
        tool_policy=tool_policy,
        retry_tool_errors=retry_tool_errors,
        tool_retry_attempts=tool_retry_attempts,
        tool_retry_delay=tool_retry_delay,
        resources=resources,
    )
    loop._bind_callbacks(
        tool_guard=tool_guard,
        history_policy=history_policy,
        on_llm_delta=on_llm_delta,
        on_tool_call_delta=on_tool_call_delta,
        summarize_observation=summarize_observation,
        redact_output=redact_output,
        parse_calls=parse_calls,
        fallback=fallback,
        on_tool_calls=on_tool_calls,
        on_tool_result=on_tool_result,
        on_event=on_event,
    )
    return await loop.run()


__all__ = [
    "BudgetSource",
    "HistoryPolicy",
    "OnToolLoopEvent",
    "ToolGuard",
    "ToolLoopResult",
    "ToolLoopStopReason",
    "ToolObservation",
    "run_tool_loop",
]
