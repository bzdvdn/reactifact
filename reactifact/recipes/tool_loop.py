"""recipes — an opt-in native tool-calling loop (§46, §47).

`reactifact.tools.native` deliberately ships *functions* for one native
tool-calling turn, not a loop (see its module docstring) — the framework keeps
that stance. But every RAG/coding app otherwise re-implements the same loop
around those functions: bounded rounds, execute the calls (often in parallel),
feed the results back, force a final answer when the model stops calling tools,
and nudge it when a *mandatory* tool never ran.

This is that loop as an explicit, opt-in **recipe** (not a core primitive, and
not a reactive `Group`): call it inside a produce when the shape fits, or ignore
it and compose `reactifact.tools.native` yourself. It returns a `ToolLoopResult` with the
final text, the full OpenAI-format transcript, and every tool observation — so a
caller can record which documents/tools were read.

    result = await run_tool_loop(
        call.context,
        system="You are a research assistant.",
        user=question,
        tools=[search_knowledge, read_source],
        mandatory="read_source",
    )
    return Answer(text=result.text)
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from ..context import Context
from ..decisions import record_decision
from ..providers import LLMProvider, LLMResponse
from ..resources import RuntimeResources
from ..streaming import ProgressKind
from ..tools import Tool, ToolError, ToolOutput, execute_tool
from ..tools.base import tool_progress
from ..tools.catalog import (
    DeferredToolGroup,
    ToolCatalog,
    ToolFilter,
    ToolSelectionContext,
    ToolSelectionObservation,
    ToolSelector,
)
from ..tools.contracts import model_output_text, truncate_text
from ..tools.native import (
    ToolCall,
    looks_like_tool_markup,
    native_complete,
    parse_tool_calls,
)


@dataclass
class ToolObservation:
    """One executed tool call: what was called and what came back."""

    call: ToolCall
    #: Full (redacted) tool output kept for the caller and trace.
    output: str = ""
    #: Compact model-facing representation (`llm_text`/`llm_data`/hook).
    model_output: str = ""
    error: str = ""
    #: Structured failure details when the tool provided them.
    error_info: ToolError | None = None
    #: Structured payload from `ToolOutput.data` (`{}` for text-only tools).
    data: Any = None
    #: The full `ToolOutput` when the call reached a tool (text/data/error
    #: together); `None` for an unknown tool or an exception.
    result: ToolOutput | None = None
    #: Executions used for this call (1 unless a retryable error was retried).
    attempts: int = 1
    #: Real target tool name when this call went through `invoke_tool`
    #: (the original `call.name`/`call.id` stay unchanged).
    target_tool: str = ""

    @property
    def name(self) -> str:
        return self.target_tool or self.call.name


#: Why `run_tool_loop` stopped.
ToolLoopStopReason = Literal[
    "completed", "max_rounds", "budget", "provider_error", "fallback"
]


@dataclass
class ToolLoopResult:
    """The loop's outcome: final text, transcript, and tool observations."""

    text: str
    messages: list[dict[str, Any]]
    observations: list[ToolObservation] = field(default_factory=list)
    rounds: int = 0
    #: `completed` (the model answered), `max_rounds`, `budget` (tool/time/
    #: token/cost), `provider_error` (no provider or a failed call), or
    #: `fallback` (the textual-markup hook produced the answer).
    stop_reason: ToolLoopStopReason = "completed"
    #: Human-readable failure detail, set for `provider_error`.
    error: str | None = None

    @property
    def tools_used(self) -> list[str]:
        return [obs.name for obs in self.observations]


def _as_message(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": json.dumps(call.args)},
    }


def _observation(
    call: ToolCall, output: ToolOutput, *, tool: Tool | None = None, attempts: int
) -> ToolObservation:
    if output.error_info is not None:
        return ToolObservation(
            call=call,
            error=output.error or str(output.error_info),
            error_info=output.error_info,
            data=output.data,
            result=output,
            attempts=attempts,
            target_tool=output.invoked_tool,
        )
    if output.error:
        return ToolObservation(
            call=call,
            error=output.error,
            data=output.data,
            result=output,
            attempts=attempts,
            target_tool=output.invoked_tool,
        )
    full = (
        output.text
        if output.text
        else json.dumps(output.data, ensure_ascii=False, default=str)
    )
    return ToolObservation(
        call=call,
        output=full,
        model_output=model_output_text(output, tool),
        data=output.data,
        result=output,
        attempts=attempts,
        target_tool=output.invoked_tool,
    )


async def _execute_one(
    tool: Tool | None,
    call: ToolCall,
    *,
    resources: RuntimeResources | None = None,
    retry_attempts: int = 1,
    retry_delay: float = 0.0,
) -> ToolObservation:
    if tool is None:
        return ToolObservation(call=call, error=f"unknown tool: {call.name!r}")
    for attempt in range(1, retry_attempts + 1):
        try:
            output = await execute_tool(tool, call.args, resources=resources)
        except Exception as exc:  # noqa: BLE001 — a tool failure is an observation
            return ToolObservation(
                call=call,
                error=f"{type(exc).__name__}: {exc}",
                attempts=attempt,
            )
        retryable = output.error_info is not None and output.error_info.retryable
        if retryable and attempt < retry_attempts:
            await asyncio.sleep(retry_delay * (2 ** (attempt - 1)))
            continue
        return _observation(call, output, tool=tool, attempts=attempt)
    raise AssertionError("unreachable: the loop always returns")


def _concurrency_key(tool: Tool | None, args: dict[str, Any]) -> Any:
    key = getattr(tool, "concurrency_key", None) if tool is not None else None
    if key is None:
        return None
    return key(args) if callable(key) else key


def _execution_batches(
    tools: dict[str, Tool], calls: list[ToolCall], *, parallel: bool
) -> list[list[ToolCall]]:
    """Split calls into concurrent batches respecting per-tool metadata.

    A tool with `parallel_safe=False` (or hidden from the LLM) is an exclusive
    barrier and runs alone; calls sharing a non-None `concurrency_key` never
    overlap. Order of results always follows the original call order.
    """
    if not parallel or len(calls) <= 1:
        return [[call] for call in calls]
    batches: list[list[ToolCall]] = []
    current: list[ToolCall] = []
    current_keys: set[Any] = set()

    def flush() -> None:
        nonlocal current, current_keys
        if current:
            batches.append(current)
            current = []
            current_keys = set()

    for call in calls:
        tool = tools.get(call.name)
        safe = tool is None or (
            getattr(tool, "parallel_safe", True)
            and getattr(tool, "visible_to_llm", True)
        )
        if not safe:
            flush()
            batches.append([call])
            continue
        key = _concurrency_key(tool, call.args)
        if key is not None and key in current_keys:
            flush()
        current.append(call)
        if key is not None:
            current_keys.add(key)
    flush()
    return batches


async def _execute(
    tools: dict[str, Tool],
    calls: list[ToolCall],
    *,
    parallel: bool,
    resources: RuntimeResources | None = None,
    retry_attempts: int = 1,
    retry_delay: float = 0.0,
) -> list[ToolObservation]:
    out: list[ToolObservation] = []
    for batch in _execution_batches(tools, calls, parallel=parallel):
        if len(batch) > 1:
            out.extend(
                await asyncio.gather(
                    *(
                        _execute_one(
                            tools.get(c.name),
                            c,
                            resources=resources,
                            retry_attempts=retry_attempts,
                            retry_delay=retry_delay,
                        )
                        for c in batch
                    )
                )
            )
        else:
            call = batch[0]
            out.append(
                await _execute_one(
                    tools.get(call.name),
                    call,
                    resources=resources,
                    retry_attempts=retry_attempts,
                    retry_delay=retry_delay,
                )
            )
    return out


def _used_call_ids(history: Sequence[dict[str, Any]]) -> set[str]:
    """Ids already present in a prepared transcript (resume safety)."""
    used: set[str] = set()
    for message in history:
        for call in message.get("tool_calls") or ():
            if isinstance(call, dict) and call.get("id"):
                used.add(str(call["id"]))
        if message.get("tool_call_id"):
            used.add(str(message["tool_call_id"]))
    return used


def _ensure_unique_call_ids(
    calls: Sequence[ToolCall], used: set[str]
) -> list[ToolCall]:
    """Give missing/duplicate calls a fresh id within this loop."""
    for call in calls:
        if not call.id or call.id in used:
            index = len(used)
            while f"call_{index}" in used:
                index += 1
            call.id = f"call_{index}"
        used.add(call.id)
    return list(calls)


def _content(observation: ToolObservation) -> str:
    if observation.error:
        return f"error: {observation.error}"
    return observation.model_output or observation.output


def _truncate(text: str, limit: int | None) -> str:
    """Caps an observation fed to the LLM, with an explicit truncation marker."""
    return truncate_text(text, limit)


def _default_observation_summary(observation: ToolObservation) -> str:
    content = _content(observation)
    excerpt = content[:240]
    suffix = "…" if len(content) > len(excerpt) else ""
    return (
        f"{excerpt}{suffix} "
        f"({len(content)} chars total; full result kept in observations)"
    )


#: Event name + payload; the same payload also goes to `Context.announce`.
OnToolLoopEvent = Callable[[str, dict[str, Any]], Any]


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
    max_rounds: int = 6,
    parallel: bool = True,
    mandatory: str | Sequence[str] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    max_observation_chars: int | None = None,
    keep_recent_observations: int | None = None,
    summarize_observation: Callable[[ToolObservation], str] | None = None,
    redact_tool_outputs: bool = False,
    redact_output: Callable[[Context, ToolCall, str], str] | None = None,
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
    """Runs native tool-calling for up to `max_rounds`, then forces an answer.

    `source` is a `Context` (budget/announce are used), a `RuntimeResources`
    (budget/redactor are used, announce is skipped), an `LLMProvider`, or
    `None` (the provider comes from `resources=`). This mirrors
    `native_complete`, so the loop is usable outside a step without building a
    `Context` just to carry the provider.

    Start from either `messages=` (a prepared transcript) or both `system=`
    and `user=`. `on_tool_calls(calls)` fires once per round, before those
    calls execute; it may be async.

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
      (via `budget_deadline`) and token/cost limits stop new rounds. The
      exhausted calls are reported back as tool errors, then the loop falls
      through to the forced answer.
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
      outputs/errors before they reach the model; `redact_output(ctx, call,
      text)` overrides that with source-aware redaction.
    - `retry_tool_errors=True` retries a tool call when it returns a
      `ToolError(retryable=True)`, up to `tool_retry_attempts` total attempts
      with exponential `tool_retry_delay` backoff. Retries count as tool
      executions for `Budget.max_tool_calls`.
    - `parse_calls` overrides how a response's tool calls are extracted (e.g.
      a textual DSML/XML codec); `fallback(ctx, history, text)` runs when no
      calls were parsed and the text looks like tool-call markup, and its
      string (when not `None`) becomes the final answer.
    - `on_tool_result(observation)` runs once per executed call with the full
      `ToolObservation` (including `result`/`data`), before the output is
      truncated for the prompt; it may be async.
    - `on_event(name, payload)` and `Context.announce(kind="agent")` report
      progress for streaming: `round_start`, `round_end`, `tool_call`,
      `tool_result`, `final`. `round_end` carries `finish_reason`, the raw
      text and the parsed tool names.
    - No provider / a failed call yields `text=""` with whatever was observed
      — the same honest-failure contract the rest of the framework uses.
    """
    if isinstance(source, Context):
        context: Context | None = source
        resources = resources or source.resources
    else:
        context = None
        if isinstance(source, RuntimeResources) and resources is None:
            resources = source
    llm_source = source if source is not None else resources
    if redact_output is not None and context is None:
        raise ValueError("run_tool_loop: redact_output requires a Context source")
    if fallback is not None and context is None:
        raise ValueError("run_tool_loop: fallback requires a Context source")

    if catalog is not None and deferred_tool_groups:
        raise ValueError(
            "run_tool_loop: pass catalog= or deferred_tool_groups=, not both"
        )
    raw_tools = dict(tools) if isinstance(tools, dict) else {t.name: t for t in tools}
    active_catalog = (
        catalog.fork(extra_tools=raw_tools)
        if catalog is not None
        else ToolCatalog(
            tools=raw_tools,
            groups=deferred_tool_groups,
            search=False,
            invoke=False,
        )
    )
    if keep_recent_observations is not None and keep_recent_observations < 0:
        raise ValueError("keep_recent_observations must be >= 0 or None")
    parse = parse_calls or parse_tool_calls
    redactor = (
        resources.redactor if redact_tool_outputs and resources is not None else None
    )
    if tool_retry_attempts < 1:
        raise ValueError("tool_retry_attempts must be >= 1")
    retry_attempts = tool_retry_attempts if retry_tool_errors else 1
    retry_delay = tool_retry_delay if retry_tool_errors else 0.0
    required = {mandatory} if isinstance(mandatory, str) else set(mandatory or ())
    budget = resources.budget if resources is not None else None
    max_tool_calls = budget.max_tool_calls if budget is not None else None
    deadline = resources.budget_deadline if resources is not None else None
    tracker = resources.budget_tracker if resources is not None else None
    if messages is not None:
        if system is not None or user is not None:
            raise ValueError("run_tool_loop: pass messages= or system=/user=, not both")
        if not messages:
            raise ValueError("run_tool_loop: messages= must not be empty")
        history: list[dict[str, Any]] = [dict(message) for message in messages]
    else:
        if system is None or user is None:
            raise ValueError("run_tool_loop: pass messages= or both system= and user=")
        history = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
    query_for_selection = user or ""
    if not query_for_selection and messages:
        for message in reversed(messages):
            content = message.get("content")
            if message.get("role") == "user" and isinstance(content, str):
                query_for_selection = content
                break
    used_call_ids = _used_call_ids(history)
    observations: list[ToolObservation] = []
    called: set[str] = set()
    rounds = 0
    executed = 0

    async def select_round_tools(round_no: int) -> dict[str, Tool]:
        selected_filter: ToolFilter | None = None
        if tool_selector is not None:
            selection_context = ToolSelectionContext(
                round=round_no,
                query=query_for_selection,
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
                    for observation in observations
                ),
                available=active_catalog.active_names(),
                loaded_groups=active_catalog.loaded_group_ids,
            )
            selected_value: Any = tool_selector(selection_context)
            if inspect.isawaitable(selected_value):
                selected_value = await selected_value
            selected_filter = selected_value
        return active_catalog.visible_tools(selected_filter)

    def budget_spent() -> bool:
        return (deadline is not None and time.monotonic() >= deadline) or (
            tracker is not None
            and budget is not None
            and tracker.exhausted(budget) is not None
        )

    async def emit(
        name: str,
        payload: dict[str, Any],
        *,
        kind: ProgressKind | str = ProgressKind.AGENT,
    ) -> None:
        message = str(payload.get("message", name))
        data = {key: value for key, value in payload.items() if key != "message"}
        if context is not None:
            context.announce(message, kind=kind, **data)
        if on_event is not None:
            result = on_event(name, payload)
            if inspect.isawaitable(result):
                await result

    def sanitize(observation: ToolObservation) -> ToolObservation:
        if redact_output is not None:
            assert context is not None
            return ToolObservation(
                call=observation.call,
                output=redact_output(context, observation.call, observation.output),
                model_output=redact_output(
                    context, observation.call, observation.model_output
                ),
                error=redact_output(context, observation.call, observation.error),
                error_info=observation.error_info,
                data=observation.data,
                result=observation.result,
                attempts=observation.attempts,
                target_tool=observation.target_tool,
            )
        if redactor is None:
            return observation
        return ToolObservation(
            call=observation.call,
            output=redactor.redact(observation.output),
            model_output=redactor.redact(observation.model_output),
            error=redactor.redact(observation.error),
            error_info=observation.error_info,
            data=observation.data,
            result=observation.result,
            attempts=observation.attempts,
            target_tool=observation.target_tool,
        )

    tool_messages: list[tuple[dict[str, Any], ToolObservation]] = []
    folded_messages: set[int] = set()

    async def fold_old_observations() -> None:
        if keep_recent_observations is None or not tool_messages:
            return
        if keep_recent_observations:
            recent_ids = {
                id(message) for message, _ in tool_messages[-keep_recent_observations:]
            }
        else:
            recent_ids = set()
        folded_now: list[str] = []
        chars_before = 0
        chars_after = 0
        for message, observation in tool_messages:
            if id(message) in recent_ids or id(message) in folded_messages:
                continue
            summary = (
                summarize_observation(observation)
                if summarize_observation is not None
                else _default_observation_summary(observation)
            )
            before = len(str(message.get("content") or ""))
            message["content"] = (
                f"Earlier tool '{observation.name}' result was compacted: {summary}"
            )
            folded_messages.add(id(message))
            folded_now.append(observation.name)
            chars_before += before
            chars_after += len(message["content"])
        if not folded_now:
            return
        detail = {
            "round": str(rounds),
            "folded": str(len(folded_now)),
            "kept": str(keep_recent_observations),
            "chars_before": str(chars_before),
            "chars_after": str(chars_after),
        }
        record_decision(
            "observations_folded",
            reason="keep_recent_observations",
            detail=detail,
        )
        await emit(
            "observations_folded",
            {
                "message": f"Compacted {len(folded_now)} older tool observation(s)",
                "round": rounds,
                "folded": len(folded_now),
                "kept": keep_recent_observations,
                "chars_before": chars_before,
                "chars_after": chars_after,
                "tools": folded_now,
            },
        )

    stop_reason: ToolLoopStopReason = "completed"
    for _ in range(max(0, max_rounds)):
        if budget_spent():
            stop_reason = "budget"
            break  # time/token/cost budget spent — fall through to the answer
        await emit("round_start", {"round": rounds + 1})
        round_tools = await select_round_tools(rounds + 1)
        response = await native_complete(
            llm_source,
            messages=history,
            tools=round_tools,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if response is None:
            return ToolLoopResult(
                "",
                history,
                observations,
                rounds,
                stop_reason="provider_error",
                error="provider call failed or no provider is configured",
            )
        rounds += 1
        calls = _ensure_unique_call_ids(parse(response), used_call_ids)
        await emit(
            "round_end",
            {
                "round": rounds,
                "finish_reason": getattr(response, "finish_reason", None),
                "text": response.text or "",
                "tool_calls": [call.name for call in calls],
            },
        )
        if calls and on_tool_calls is not None:
            callback = on_tool_calls(calls)
            if inspect.isawaitable(callback):
                await callback
        if not calls:
            if required - called:
                # mandatory tool not used yet — nudge and keep going
                history.append({"role": "assistant", "content": response.text})
                missing = ", ".join(sorted(required - called))
                history.append(
                    {
                        "role": "user",
                        "content": f"You must call {missing} before answering.",
                    }
                )
                continue
            if fallback is not None and looks_like_tool_markup(response.text):
                assert context is not None
                fallback_text = await fallback(context, history, response.text)
                if fallback_text is not None:
                    await emit("final", {"text": fallback_text, "fallback": True})
                    return ToolLoopResult(
                        fallback_text,
                        history,
                        observations,
                        rounds,
                        stop_reason="fallback",
                    )
            await emit("final", {"text": response.text})
            return ToolLoopResult(response.text, history, observations, rounds)

        history.append(
            {
                "role": "assistant",
                "content": response.text or "",
                "tool_calls": [_as_message(c) for c in calls],
            }
        )
        to_run = calls
        skipped: list[ToolCall] = []
        if max_tool_calls is not None:
            remaining = max(0, max_tool_calls - executed)
            to_run, skipped = calls[:remaining], calls[remaining:]
        for call in to_run:
            tool = round_tools.get(call.name)
            progress_text = (
                tool_progress(tool, call.args, redactor) if tool is not None else None
            )
            await emit(
                "tool_call",
                {
                    "message": progress_text or f"Calling tool '{call.name}'…",
                    "tool": call.name,
                    "args": call.args,
                    "phase": "start",
                },
                kind=ProgressKind.TOOL,
            )
        batch = (
            await _execute(
                round_tools,
                to_run,
                parallel=parallel,
                resources=resources,
                retry_attempts=retry_attempts,
                retry_delay=retry_delay,
            )
            if to_run
            else []
        )
        batch.extend(
            ToolObservation(
                call=call,
                error="tool-call budget exhausted; answer from the data already gathered",
            )
            for call in skipped
        )
        batch = [sanitize(observation) for observation in batch]
        if on_tool_result is not None:
            for observation in batch:
                callback = on_tool_result(observation)
                if inspect.isawaitable(callback):
                    await callback
        executed += sum(observation.attempts for observation in batch[: len(to_run)])
        observations.extend(batch)
        called.update(c.name for c in to_run)
        for observation in batch:
            content = _content(observation)
            await emit(
                "tool_result",
                {
                    "message": (
                        f"Tool '{observation.name}' failed"
                        if observation.error
                        else f"Tool '{observation.name}' returned {len(content)} chars"
                    ),
                    "tool": observation.name,
                    "phase": "end",
                    "ok": not observation.error,
                    "error": bool(observation.error),
                    "chars": len(content),
                },
                kind=ProgressKind.TOOL,
            )
            tool = round_tools.get(observation.call.name)
            if observation.target_tool:
                target_tool = active_catalog.peek(observation.target_tool)
                if target_tool is not None:
                    tool = target_tool
            limit = getattr(tool, "max_observation_chars", None)
            if limit is None:
                limit = max_observation_chars
            message = {
                "role": "tool",
                "tool_call_id": observation.call.id,
                "content": _truncate(content, limit),
            }
            history.append(message)
            tool_messages.append((message, observation))
        await fold_old_observations()
        if skipped:
            stop_reason = "budget"
            break  # tool-call budget spent — force the answer now

    # out of rounds (or budget) — force a plain answer without tools
    if stop_reason == "completed":
        stop_reason = "max_rounds"
    response = await native_complete(
        llm_source, messages=history, temperature=temperature, max_tokens=max_tokens
    )
    text = response.text if response is not None else ""
    if response is None and stop_reason == "max_rounds":
        stop_reason = "provider_error"
    await emit("final", {"text": text})
    return ToolLoopResult(
        text,
        history,
        observations,
        rounds,
        stop_reason=stop_reason,
        error=(
            "provider call failed or no provider is configured"
            if response is None
            else None
        ),
    )


__all__ = [
    "ToolLoopResult",
    "ToolLoopStopReason",
    "ToolObservation",
    "run_tool_loop",
]
