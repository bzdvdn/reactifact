"""Reusable `ToolLoop` class for the core native/DSML tool-calling loop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from ...context import Context
from ...context_builder import TokenCounter
from ...providers import LLMProvider, LLMResponse
from ...resources import RuntimeResources
from ..base import Tool
from ..catalog import DeferredToolGroup, ToolCatalog, ToolSelector
from ..native import ToolCall, parse_tool_calls_with_textual
from ..pacing import ToolPacing
from ..policy import ToolPolicy
from .compaction import SummarizeHistory, TokenBudgetHistoryCompactor
from .events import ToolLoopEvent, ToolLoopEventListener
from .execution import _default_observation_summary
from .models import (
    ToolLoopResult,
    ToolObservation,
)
from .runner import _LoopRunner


@dataclass
class ToolLoop:
    """Reusable native tool-calling loop over `reactifact.tools.native`.

    Configure a loop once (`system`, tools, catalog/selector, hooks, budgets) and
    call `await loop.run(source, user=...)`; per-run transcript/observation state
    lives inside `run()`, so one configured `ToolLoop` can be reused or shared by
    concurrent runs. Override the hook methods (`on_event`, `on_tool_result`,
    `guard_tool`, `compact_history`, `summarize_observation`, `fallback`,
    `redact_output`) in a subclass for custom policy/observability.
    The deprecated `run_tool_loop(...)` compatibility wrapper lives in
    `reactifact.recipes.tool_loop`.

    Runs native tool-calling for up to `max_rounds`, then forces an answer.

    `source` is a `Context` (budget/announce are used), a `RuntimeResources`
    (budget/redactor are used, announce is skipped), an `LLMProvider`, or
    `None` (the provider comes from `resources=`). This mirrors
    `native_complete`, so the loop is usable outside a step without building a
    `Context` just to carry the provider.

    Start from either `messages=` (a prepared transcript) or both `system=`
    and `user=`. `ToolCallsReady` fires once per round, before those calls
    execute; it may be async.

    - A turn that returns no tool calls ends the loop with its text.
    - Tool calls are executed (in parallel by default) and their results fed
      back as `tool` history.
    - `mandatory` (a tool name or names that *must* run): while none has been
      called and rounds remain, a reminder is injected so the model is nudged
      rather than the loop silently finishing without it.
    - If `max_rounds` is reached without a final answer, one more call is made
      with no tools, to force a plain-text answer.
    - The turn's `Budget` (`resources.budget`) is honoured between rounds, like
      `ToolUse`'s own loop: `max_tool_calls` caps executed calls, `max_seconds`
      (via `budget_deadline`) and token/cost limits stop new rounds. An explicit
      `max_tool_calls=` on the loop overrides `budget.max_tool_calls` (`0`
      executes no calls). The exhausted calls are reported back as tool errors,
      then the loop falls through to the forced answer.
    - `max_observation_chars` truncates each tool result before it goes back
      to the model (the returned `observations` keep the full text). A tool's
      own `max_observation_chars` overrides this value.
    - Model-facing text is `ToolOutput.llm_text`, then `llm_data`, then
      `Tool.compact_for_model(data)`, then the full `text`/`data` fallback;
      `observations` keep the full `output`/`data`/`result`.
    - `keep_recent_observations=N` keeps the last N tool messages full and
      replaces older ones with a short summary (override with
      `summarize_observation(observation)`), emitting an `observations_folded`
      event and decision while `observations` still retains everything.
    - `deferred_tool_groups` (or `catalog=`) exposes a built-in `load_tools`
      tool: only group names are advertised until the model loads a group's
      schemas. `load_tools(group_id, tool_names=[...])` activates only the
      listed tools; loaded-but-unrequested tools stay cached but hidden.
    - `catalog=ToolCatalog(...)` adds optional `search_tools`/`invoke_tool`
      built-ins and a `resolver`/`ranker`; `tool_selector` chooses visible
      tools per round from a `ToolSelectionContext`.
    - Per-tool `parallel_safe=False` makes a call an exclusive sequential
      barrier; calls sharing a non-None `concurrency_key` never overlap.
    - `redact_tool_outputs=True` applies the resources `redactor` to tool
      outputs/errors before they reach the model; override `redact_output`
      for source-aware redaction.
    - `retry_tool_errors=True` retries a tool call when it returns a
      `ToolError(retryable=True)`, up to `tool_retry_attempts` total attempts
      with exponential `tool_retry_delay` backoff. Retries count as tool
      executions for the effective `max_tool_calls` limit.
    - Built-in tool-call parsing handles native `message.tool_calls` plus
      DSML/XML textual fallback. When a final response (including the forced
      answer after `max_rounds`) still contains tool markup, override
      `fallback(context, history, text)` to recover an answer: a non-empty,
      markup-free return becomes `text` with `stop_reason="fallback"`.
      Otherwise markup is filtered and `ToolLoopResult.text` is `""` — raw
      DSML/XML never leaks out.
    - Override `on_tool_result(observation)` to observe each executed call with
      the full `ToolObservation` (including `result`/`data`), before the output
      is truncated for the prompt.
    - Override `on_event(event: ToolLoopEvent)` to receive typed lifecycle
      events: `RoundStarted`, `RoundEnded`, `ToolCallsReady`, `TextDelta`,
      `ToolCallDeltaEvent`, `ToolCallStarted`, `ToolResultReady`,
      `ObservationsFolded` and `FinalAnswer`. Each has typed fields plus
      `kind`/`to_payload()`/`to_dict()`. Lifecycle events also go through
      `Context.announce` progress when the source is a `Context`.
    - `stream=True` uses `native_stream` + `NativeStreamAccumulator`; text and
      tool-call deltas are emitted as `TextDelta` / `ToolCallDeltaEvent`
      through `on_event`, while the loop still sees a complete response per
      round. `ReasoningDelta` carries provider thinking deltas separately from
      `TextDelta`.
    - Pass `on_event=` to `run()` for a per-run listener (sync or async), or
      iterate `async for event in loop.iter_events(...)` to consume the typed
      event stream live. `on_event` subclasses still run first.
    - Override `guard_tool(tool, call)` to return a reason string blocking that
      call before execution; a blocked call becomes a failed observation
      (`TOOL_BLOCKED`). A declarative `tool_policy=` object is evaluated first
      (allow/deny/approve, with decisions recorded in the trace) and then the
      `guard_tool` hook runs. Malformed tool-call JSON is rejected as
      `BAD_ARGS` before execution.
    - Pass `tool_pacing=ToolPacing(...)` to bound concurrent tool calls
      (`max_concurrent`), rate-limit attempts (`rate_limit` /
      `per_tool_rate_limits`) and open a per-tool circuit breaker
      (`circuit_breaker=CircuitBreakerPolicy(...)`) that returns a
      `CIRCUIT_OPEN` observation instead of hammering a failing tool.
    - Override `compact_history(history, observations, round_no)` to rewrite or
      prune history after each round (token-aware pruning, external observation
      store substitutions, etc.). Pass `history_max_tokens=` (and optional
      `history_token_counter=`/`history_keep_recent=`/`history_summarize=`) to
      use the built-in `TokenBudgetHistoryCompactor` without a subclass; it
      folds older message/tool-call groups into a bounded summary message while
      always keeping the newest `history_keep_recent` groups.
    - `final_answer_on_budget=False` returns `stop_reason="budget"` with an
      empty text instead of spending one more provider call after the budget
      is exhausted; `final_answer_on_budget="last_text"` returns
      `last_assistant_text` as `text` without another provider call (default
      `True` keeps the forced plain-text answer). `ToolLoopResult.budget_source`
      tells which limit stopped the loop.
    - No provider / a failed call yields `text=""` with whatever was observed
      — the same honest-failure contract the rest of the framework uses.

    """

    source: Context | RuntimeResources | LLMProvider | None = None
    system: str | None = None
    user: str | None = None
    messages: Sequence[dict[str, Any]] | None = None
    tools: Sequence[Tool] | dict[str, Tool] = ()
    deferred_tool_groups: Sequence[DeferredToolGroup] = ()
    catalog: ToolCatalog | None = None
    tool_selector: ToolSelector | None = None
    stream: bool = False
    max_rounds: int = 6
    max_tool_calls: int | None = None
    parallel: bool = True
    final_answer_on_budget: bool | Literal["last_text"] = True
    mandatory: str | Sequence[str] | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    max_observation_chars: int | None = None
    keep_recent_observations: int | None = None
    history_max_tokens: int | None = None
    history_token_counter: TokenCounter | None = None
    history_keep_recent: int = 1
    history_summarize: SummarizeHistory | None = None
    redact_tool_outputs: bool = False
    tool_policy: ToolPolicy | None = None
    tool_pacing: ToolPacing | None = None
    retry_tool_errors: bool = False
    tool_retry_attempts: int = 2
    tool_retry_delay: float = 0.5
    resources: RuntimeResources | None = None

    def __post_init__(self) -> None:
        if self.catalog is not None and self.deferred_tool_groups:
            raise ValueError(
                "ToolLoop: pass catalog= or deferred_tool_groups=, not both"
            )
        if (
            self.keep_recent_observations is not None
            and self.keep_recent_observations < 0
        ):
            raise ValueError("ToolLoop: keep_recent_observations must be >= 0 or None")
        if self.tool_retry_attempts < 1:
            raise ValueError("ToolLoop: tool_retry_attempts must be >= 1")
        if self.max_tool_calls is not None and self.max_tool_calls < 0:
            raise ValueError("ToolLoop: max_tool_calls must be >= 0 or None")
        if self.history_max_tokens is not None and self.history_max_tokens < 1:
            raise ValueError("ToolLoop: history_max_tokens must be >= 1 or None")
        if self.history_keep_recent < 1:
            raise ValueError("ToolLoop: history_keep_recent must be >= 1")

    # -- overrideable hooks -------------------------------------------------

    async def on_event(self, event: ToolLoopEvent) -> None:
        """Called for each typed loop lifecycle event."""
        return None

    async def on_tool_result(self, observation: ToolObservation) -> None:
        """Called once per tool call with the sanitized full observation."""
        return None

    async def guard_tool(self, tool: Tool, call: ToolCall) -> str | None:
        """Return a reason string to block `call`, or `None` to allow it."""
        return None

    async def compact_history(
        self,
        history: list[dict[str, Any]],
        observations: list[ToolObservation],
        round_no: int,
    ) -> None:
        """Rewrite/prune the mutable OpenAI-format history after a round."""
        if self.history_max_tokens is None:
            return None
        compactor = TokenBudgetHistoryCompactor(
            max_tokens=self.history_max_tokens,
            token_counter=self.history_token_counter,
            summarize=self.history_summarize,
            keep_recent=self.history_keep_recent,
        )
        await compactor(history, observations, round_no)

    def summarize_observation(self, observation: ToolObservation) -> str:
        """Summary used when an older tool message is folded."""
        return _default_observation_summary(observation)

    def _parse_calls(self, response: LLMResponse) -> list[ToolCall]:
        """Built-in native (plus DSML/textual fallback) tool-call parsing."""
        return parse_tool_calls_with_textual(response)

    async def fallback(
        self,
        context: Context,
        history: list[dict[str, Any]],
        text: str,
    ) -> str | None:
        """Optional final-answer fallback when the model emits tool markup."""
        return None

    def redact_output(self, context: Context, call: ToolCall, text: str) -> str | None:
        """Optional custom model-facing redaction; `None` falls back to resource redactor."""
        return None

    async def run(
        self,
        source: Context | RuntimeResources | LLMProvider | None = None,
        *,
        user: str | None = None,
        messages: Sequence[dict[str, Any]] | None = None,
        resources: RuntimeResources | None = None,
        on_event: ToolLoopEventListener | None = None,
    ) -> ToolLoopResult:
        """Run the configured loop against `source` for this turn.

        `on_event=` is an optional per-run typed listener; the subclass
        `on_event` hook still runs first.
        """
        return await _LoopRunner(
            self,
            source=source,
            user=user,
            messages=messages,
            resources=resources,
            on_event=on_event,
        ).run()

    async def iter_events(
        self,
        source: Context | RuntimeResources | LLMProvider | None = None,
        *,
        user: str | None = None,
        messages: Sequence[dict[str, Any]] | None = None,
        resources: RuntimeResources | None = None,
    ) -> AsyncIterator[ToolLoopEvent]:
        """Runs the loop and yields typed events as they happen.

        The generator finishes after `FinalAnswer`; get observations/history
        via `run(on_event=...)` when you need the final `ToolLoopResult`.
        Breaking out of the iterator cancels the run.
        """
        queue: asyncio.Queue[ToolLoopEvent | object] = asyncio.Queue()
        done = object()

        async def listener(event: ToolLoopEvent) -> None:
            await queue.put(event)

        async def runner() -> None:
            try:
                await self.run(
                    source,
                    user=user,
                    messages=messages,
                    resources=resources,
                    on_event=listener,
                )
            finally:
                queue.put_nowait(done)

        task = asyncio.create_task(runner())
        try:
            while True:
                item = await queue.get()
                if item is done:
                    break
                yield item  # type: ignore[misc]
            await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


__all__ = ["ToolLoop"]
