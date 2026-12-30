"""Per-run execution engine for `ToolLoop` (all state is local to one run)."""

from __future__ import annotations

import inspect
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ...budget import RunOutcome
from ...context import Context
from ...decisions import record_decision
from ...logging import get_logger
from ...providers import LLMProvider, LLMResponse
from ...resources import RuntimeResources
from ...streaming import ProgressKind
from ..base import Tool, tool_progress
from ..catalog import (
    ToolCatalog,
    ToolFilter,
    ToolSelectionContext,
    ToolSelectionObservation,
)
from ..native import (
    NativeStreamAccumulator,
    ToolCall,
    looks_like_tool_markup,
    native_complete,
    native_stream,
)
from ..policy import evaluate_tool_policy
from .events import (
    FinalAnswer,
    ObservationsFolded,
    ReasoningDelta,
    RoundEnded,
    RoundStarted,
    TextDelta,
    ToolCallDeltaEvent,
    ToolCallsReady,
    ToolCallStarted,
    ToolLoopEvent,
    ToolLoopEventListener,
    ToolResultReady,
)
from .execution import (
    _as_message,
    _content,
    _ensure_unique_call_ids,
    _execute,
    _truncate,
    _used_call_ids,
)
from .models import BudgetSource, ToolLoopResult, ToolLoopStopReason, ToolObservation

if TYPE_CHECKING:
    from .loop import ToolLoop

logger = get_logger(__name__)


def _usable_answer(text: str | None) -> bool:
    return (
        isinstance(text, str)
        and bool(text.strip())
        and not looks_like_tool_markup(text)
    )


class _LoopRunner:
    """Executes one `ToolLoop.run()` call with isolated per-run state."""

    def __init__(
        self,
        loop: ToolLoop,
        *,
        source: Context | RuntimeResources | LLMProvider | None = None,
        user: str | None = None,
        messages: Sequence[dict[str, Any]] | None = None,
        resources: RuntimeResources | None = None,
        on_event: ToolLoopEventListener | None = None,
    ) -> None:
        self.cfg = loop
        self.on_event = on_event
        self.source = source if source is not None else loop.source
        self.user = user if user is not None else loop.user
        self.messages = messages if messages is not None else loop.messages
        self.resources = resources if resources is not None else loop.resources
        self._prepare()

    def _prepare(self) -> None:
        cfg = self.cfg
        source = self.source
        resources = self.resources
        if isinstance(source, Context):
            self.context: Context | None = source
            resources = resources or source.resources
        else:
            self.context = None
            if isinstance(source, RuntimeResources) and resources is None:
                resources = source
        self.resources = resources
        self.llm_source = source if source is not None else resources

        raw_tools = (
            dict(cfg.tools)
            if isinstance(cfg.tools, dict)
            else {tool.name: tool for tool in cfg.tools}
        )
        self.catalog = (
            cfg.catalog.fork(extra_tools=raw_tools)
            if cfg.catalog is not None
            else ToolCatalog(
                tools=raw_tools,
                groups=cfg.deferred_tool_groups,
                search=False,
                invoke=False,
            )
        )
        self.redactor = (
            resources.redactor
            if cfg.redact_tool_outputs and resources is not None
            else None
        )
        self.retry_attempts = cfg.tool_retry_attempts if cfg.retry_tool_errors else 1
        self.retry_delay = cfg.tool_retry_delay if cfg.retry_tool_errors else 0.0
        self.required = (
            {cfg.mandatory}
            if isinstance(cfg.mandatory, str)
            else set(cfg.mandatory or ())
        )
        self.budget = resources.budget if resources is not None else None
        self.pacing = cfg.tool_pacing
        if cfg.max_tool_calls is not None:
            self.max_tool_calls: int | None = cfg.max_tool_calls
        else:
            self.max_tool_calls = (
                self.budget.max_tool_calls if self.budget is not None else None
            )
        self.deadline = resources.budget_deadline if resources is not None else None
        self.tracker = resources.budget_tracker if resources is not None else None

        self.history = self._initial_history()
        self.query_for_selection = self._query_for_selection()
        self.used_call_ids = _used_call_ids(self.history)
        self.observations: list[ToolObservation] = []
        self.called: set[str] = set()
        self.rounds = 0
        self.executed = 0
        self.tool_messages: list[tuple[dict[str, Any], ToolObservation]] = []
        self.folded_messages: set[int] = set()
        self.stop_reason: ToolLoopStopReason = "completed"
        self.budget_source: BudgetSource | None = None
        self.last_assistant_text = ""

    def _initial_history(self) -> list[dict[str, Any]]:
        messages = self.messages
        if messages is not None:
            if self.cfg.system is not None or self.user is not None:
                raise ValueError("ToolLoop: pass messages= or system=/user=, not both")
            if not messages:
                raise ValueError("ToolLoop: messages= must not be empty")
            return [dict(message) for message in messages]
        if self.cfg.system is None or self.user is None:
            raise ValueError("ToolLoop: pass messages= or both system= and user=")
        return [
            {"role": "system", "content": self.cfg.system},
            {"role": "user", "content": self.user},
        ]

    def _query_for_selection(self) -> str:
        if self.user:
            return self.user
        for message in reversed(self.messages or ()):
            content = message.get("content")
            if message.get("role") == "user" and isinstance(content, str):
                return content
        return ""

    async def run(self) -> ToolLoopResult:
        for _ in range(max(0, self.cfg.max_rounds)):
            source = self._budget_source()
            if source is not None:
                self.stop_reason = "budget"
                self.budget_source = self.budget_source or source
                break
            result = await self._run_round()
            if result is not None:
                return result
            if self.stop_reason != "completed":
                break
        return await self._finish()

    def _remember_text(self, text: str | None) -> None:
        if _usable_answer(text):
            self.last_assistant_text = text or ""

    async def _safe_final_text(self, text: str) -> tuple[str, bool]:
        """Return `(text, used_fallback)`, never leaking tool markup."""
        if not looks_like_tool_markup(text):
            return text, False
        if self.context is not None:
            fallback_text = await self.cfg.fallback(self.context, self.history, text)
            if _usable_answer(fallback_text):
                return fallback_text or "", True
        return "", False

    async def _run_round(self) -> ToolLoopResult | None:
        cfg = self.cfg
        await self._emit(RoundStarted(round=self.rounds + 1))
        round_tools = await self._select_round_tools(self.rounds + 1)
        response = await self._complete(self.history, round_tools)
        if response is None:
            return self._provider_error()
        self._remember_text(response.text)
        self.rounds += 1
        calls = _ensure_unique_call_ids(cfg._parse_calls(response), self.used_call_ids)
        await self._emit(
            RoundEnded(
                round=self.rounds,
                finish_reason=getattr(response, "finish_reason", None),
                text=response.text or "",
                tool_calls=[call.name for call in calls],
            )
        )
        if calls:
            await self._emit(ToolCallsReady(round=self.rounds, calls=list(calls)))
        if not calls:
            return await self._finish_without_calls(response)

        self.history.append(
            {
                "role": "assistant",
                "content": response.text or "",
                "tool_calls": [_as_message(c) for c in calls],
            }
        )
        await self._execute_calls(round_tools, calls)
        return None

    async def _finish_without_calls(
        self, response: LLMResponse
    ) -> ToolLoopResult | None:
        if self.required - self.called:
            self.history.append({"role": "assistant", "content": response.text})
            missing = ", ".join(sorted(self.required - self.called))
            self.history.append(
                {
                    "role": "user",
                    "content": f"You must call {missing} before answering.",
                }
            )
            return None
        text, used_fallback = await self._safe_final_text(response.text)
        stop_reason: ToolLoopStopReason = "fallback" if used_fallback else "completed"
        await self._emit(
            FinalAnswer(
                text=text,
                stop_reason=stop_reason,
                budget_source=self.budget_source,
                fallback=used_fallback,
            )
        )
        return ToolLoopResult(
            text,
            self.history,
            self.observations,
            self.rounds,
            stop_reason=stop_reason,
            budget_source=self.budget_source,
            last_assistant_text=self.last_assistant_text,
        )

    async def _execute_calls(
        self, round_tools: dict[str, Tool], calls: Sequence[ToolCall]
    ) -> None:
        cfg = self.cfg
        to_run: Sequence[ToolCall] = calls
        skipped: Sequence[ToolCall] = ()
        if self.max_tool_calls is not None:
            remaining = max(0, self.max_tool_calls - self.executed)
            to_run, skipped = calls[:remaining], calls[remaining:]
        for call in to_run:
            tool = round_tools.get(call.name)
            progress_text = (
                tool_progress(tool, call.args, self.redactor)
                if tool is not None
                else None
            )
            await self._emit(
                ToolCallStarted(
                    round=self.rounds,
                    call_id=call.id,
                    tool=call.name,
                    target_tool=self._target_tool_for_call(call),
                    args=call.args,
                    message=progress_text or f"Calling tool '{call.name}'…",
                ),
                kind=ProgressKind.TOOL,
            )
        batch = (
            await _execute(
                round_tools,
                list(to_run),
                parallel=cfg.parallel,
                resources=self.resources,
                retry_attempts=self.retry_attempts,
                retry_delay=self.retry_delay,
                tool_guard=self._tool_guard(),
                pacing=self.pacing,
            )
            if to_run
            else []
        )
        batch.extend(
            ToolObservation(
                call=call,
                error=(
                    "tool-call budget exhausted; answer from the data already gathered"
                ),
            )
            for call in skipped
        )
        batch = [self._sanitize(observation) for observation in batch]
        for observation in batch:
            await cfg.on_tool_result(observation)
        self.executed += sum(
            observation.attempts for observation in batch[: len(to_run)]
        )
        self.observations.extend(batch)
        self.called.update(c.name for c in to_run)
        for observation in batch:
            await self._record_tool_observation(round_tools, observation)
        await self._fold_old_observations()
        await cfg.compact_history(self.history, self.observations, self.rounds)
        if skipped:
            self.stop_reason = "budget"
            self.budget_source = self.budget_source or "tool_calls"

    def _tool_guard(self) -> Any:
        cfg = self.cfg
        policy = cfg.tool_policy
        if policy is None:
            return cfg.guard_tool

        async def guard(tool: Tool, call: ToolCall) -> str | None:
            decision = await evaluate_tool_policy(policy, tool, call, self.context)
            record_decision(
                "tool_policy",
                reason=decision.code or decision.action,
                detail={
                    "round": str(self.rounds),
                    "tool": tool.name,
                    "call_id": call.id,
                    "action": decision.action,
                    "code": decision.code,
                },
            )
            if not decision.allowed:
                label = decision.code or decision.action
                detail = decision.reason or f"tool '{tool.name}' blocked by policy"
                return f"{label}: {detail}"
            return await cfg.guard_tool(tool, call)

        return guard

    def _target_tool_for_call(self, call: ToolCall) -> str:
        if call.name == "invoke_tool" and isinstance(call.args, dict):
            target = call.args.get("name")
            if isinstance(target, str):
                return target
        return ""

    async def _record_tool_observation(
        self, round_tools: dict[str, Tool], observation: ToolObservation
    ) -> None:
        content = _content(observation)
        await self._emit(
            ToolResultReady(
                round=self.rounds,
                call_id=observation.call.id,
                tool=observation.name,
                target_tool=observation.target_tool
                or self._target_tool_for_call(observation.call),
                ok=not observation.error,
                error=bool(observation.error),
                chars=len(content),
                message=(
                    f"Tool '{observation.name}' failed"
                    if observation.error
                    else f"Tool '{observation.name}' returned {len(content)} chars"
                ),
            ),
            kind=ProgressKind.TOOL,
        )
        tool = round_tools.get(observation.call.name)
        if observation.target_tool:
            target_tool = self.catalog.peek(observation.target_tool)
            if target_tool is not None:
                tool = target_tool
        limit = getattr(tool, "max_observation_chars", None)
        if limit is None:
            limit = self.cfg.max_observation_chars
        message = {
            "role": "tool",
            "tool_call_id": observation.call.id,
            "content": _truncate(content, limit),
        }
        self.history.append(message)
        self.tool_messages.append((message, observation))

    async def _finish(self) -> ToolLoopResult:
        cfg = self.cfg
        if self.stop_reason == "completed":
            self.stop_reason = "max_rounds"
        budget_mode = cfg.final_answer_on_budget
        if self.stop_reason == "budget" and (
            budget_mode is False or budget_mode == "last_text"
        ):
            text = self.last_assistant_text if budget_mode == "last_text" else ""
            error: str | None = "budget exhausted before final answer"
            if budget_mode == "last_text" and text:
                error = None
            await self._emit(
                FinalAnswer(
                    text=text,
                    stop_reason="budget",
                    budget_source=self.budget_source,
                    budget=True,
                )
            )
            return ToolLoopResult(
                text,
                self.history,
                self.observations,
                self.rounds,
                stop_reason="budget",
                error=error,
                budget_source=self.budget_source,
                last_assistant_text=self.last_assistant_text,
            )
        response = await self._complete(self.history, {})
        raw_text = response.text if response is not None else ""
        self._remember_text(raw_text)
        if response is None and self.stop_reason == "max_rounds":
            self.stop_reason = "provider_error"
        text, used_fallback = (
            await self._safe_final_text(raw_text)
            if response is not None
            else ("", False)
        )
        if used_fallback:
            self.stop_reason = "fallback"
        await self._emit(
            FinalAnswer(
                text=text,
                stop_reason=self.stop_reason,
                budget_source=self.budget_source,
                fallback=used_fallback,
            )
        )
        return ToolLoopResult(
            text,
            self.history,
            self.observations,
            self.rounds,
            stop_reason=self.stop_reason,
            error=(
                "provider call failed or no provider is configured"
                if response is None
                else None
            ),
            budget_source=self.budget_source,
            last_assistant_text=self.last_assistant_text,
        )

    def _provider_error(self) -> ToolLoopResult:
        return ToolLoopResult(
            "",
            self.history,
            self.observations,
            self.rounds,
            stop_reason="provider_error",
            error="provider call failed or no provider is configured",
            budget_source=self.budget_source,
            last_assistant_text=self.last_assistant_text,
        )

    async def _select_round_tools(self, round_no: int) -> dict[str, Tool]:
        selected_filter: ToolFilter | None = None
        selector = self.cfg.tool_selector
        if selector is not None:
            selection_context = ToolSelectionContext(
                round=round_no,
                query=self.query_for_selection,
                observations=tuple(
                    ToolSelectionObservation(
                        tool=observation.name,
                        result=(
                            observation.model_output
                            or observation.output
                            or observation.error
                        ),
                        ok=not bool(observation.error),
                        error=observation.error or "",
                    )
                    for observation in self.observations
                ),
                available=self.catalog.active_names(),
                loaded_groups=self.catalog.loaded_group_ids,
            )
            selected_value: Any = selector(selection_context)
            if inspect.isawaitable(selected_value):
                selected_value = await selected_value
            selected_filter = selected_value
        return self.catalog.visible_tools(selected_filter)

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        tools: Sequence[Tool] | dict[str, Tool],
    ) -> LLMResponse | None:
        cfg = self.cfg
        if not cfg.stream:
            return await native_complete(
                self.llm_source,
                messages=messages,
                tools=tools,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
            )
        accumulator = NativeStreamAccumulator()
        saw_chunk = False
        round_no = self.rounds + 1
        try:
            async for chunk in native_stream(
                self.llm_source,
                messages=messages,
                tools=tools,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
            ):
                saw_chunk = True
                accumulator.feed(chunk)
                if chunk.reasoning:
                    await self._emit(
                        ReasoningDelta(reasoning=chunk.reasoning, round=round_no)
                    )
                if chunk.text:
                    await self._emit(TextDelta(text=chunk.text, round=round_no))
                for delta in chunk.tool_calls:
                    await self._emit(
                        ToolCallDeltaEvent(
                            round=round_no,
                            index=delta.index,
                            call_id=delta.id or "",
                            delta=delta,
                        )
                    )
        except Exception as exc:  # noqa: BLE001 — provider failure is an outcome
            logger.warning("ToolLoop: streaming provider call failed: %r", exc)
            return None
        if not saw_chunk:
            return None
        return accumulator.response()

    def _budget_source(self) -> BudgetSource | None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            return "seconds"
        if self.tracker is not None and self.budget is not None:
            outcome = self.tracker.exhausted(self.budget)
            if outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED:
                return "tokens"
            if outcome == RunOutcome.BUDGET_COST_EXCEEDED:
                return "cost"
        return None

    async def _emit(
        self,
        event: ToolLoopEvent,
        *,
        kind: ProgressKind | str = ProgressKind.AGENT,
    ) -> None:
        if self.context is not None:
            data = {
                key: value
                for key, value in event.to_payload().items()
                if key != "message"
            }
            self.context.announce(event.progress_message, kind=kind, **data)
        await self.cfg.on_event(event)
        if self.on_event is not None:
            result = self.on_event(event)
            if inspect.isawaitable(result):
                await result

    def _sanitize(self, observation: ToolObservation) -> ToolObservation:
        cfg = self.cfg

        def clean(text: str) -> str:
            if not text:
                return text
            if self.context is not None:
                custom = cfg.redact_output(self.context, observation.call, text)
                if custom is not None:
                    return custom
            if self.redactor is not None:
                return self.redactor.redact(text)
            return text

        output = clean(observation.output)
        model_output = clean(observation.model_output)
        error = clean(observation.error)
        if (
            output == observation.output
            and model_output == observation.model_output
            and error == observation.error
        ):
            return observation
        return ToolObservation(
            call=observation.call,
            output=output,
            model_output=model_output,
            error=error,
            error_info=observation.error_info,
            data=observation.data,
            result=observation.result,
            attempts=observation.attempts,
            target_tool=observation.target_tool,
        )

    async def _fold_old_observations(self) -> None:
        keep = self.cfg.keep_recent_observations
        if keep is None or not self.tool_messages:
            return
        recent_ids = (
            {id(message) for message, _ in self.tool_messages[-keep:]}
            if keep
            else set()
        )
        folded_now: list[str] = []
        chars_before = 0
        chars_after = 0
        for message, observation in self.tool_messages:
            if id(message) in recent_ids or id(message) in self.folded_messages:
                continue
            summary = self.cfg.summarize_observation(observation)
            before = len(str(message.get("content") or ""))
            message["content"] = (
                f"Earlier tool '{observation.name}' result was compacted: {summary}"
            )
            self.folded_messages.add(id(message))
            folded_now.append(observation.name)
            chars_before += before
            chars_after += len(message["content"])
        if not folded_now:
            return
        detail = {
            "round": str(self.rounds),
            "folded": str(len(folded_now)),
            "kept": str(keep),
            "chars_before": str(chars_before),
            "chars_after": str(chars_after),
        }
        record_decision(
            "observations_folded",
            reason="keep_recent_observations",
            detail=detail,
        )
        await self._emit(
            ObservationsFolded(
                round=self.rounds,
                folded=len(folded_now),
                kept=keep,
                chars_before=chars_before,
                chars_after=chars_after,
                tools=folded_now,
                message=f"Compacted {len(folded_now)} older tool observation(s)",
            )
        )


__all__ = ["_LoopRunner"]
