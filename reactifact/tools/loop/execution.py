"""Tool execution and observation helpers for the tool loop."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Sequence
from typing import Any

from ...resources import RuntimeResources
from ..base import Tool
from ..contracts import ToolError, ToolOutput, model_output_text, truncate_text
from ..native import ToolCall
from ..pacing import ToolPacing
from ..runlog import execute_tool
from .models import ToolGuard, ToolObservation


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
    tool_guard: ToolGuard | None = None,
    pacing: ToolPacing | None = None,
) -> ToolObservation:
    if call.parse_error:
        message = call.parse_error
        if "expected a JSON object" not in message:
            message = f"{message}; expected a JSON object"
        return ToolObservation(
            call=call,
            error=message,
            error_info=ToolError(code="BAD_ARGS", message=message, retryable=False),
        )
    if tool is None:
        return ToolObservation(call=call, error=f"unknown tool: {call.name!r}")
    if pacing is not None:
        blocked_by_circuit = pacing.blocked_reason(tool.name)
        if blocked_by_circuit:
            return ToolObservation(
                call=call,
                error=blocked_by_circuit,
                error_info=ToolError(
                    code="CIRCUIT_OPEN",
                    message=blocked_by_circuit,
                    retryable=False,
                ),
            )
    if tool_guard is not None:
        blocked = tool_guard(tool, call)
        if inspect.isawaitable(blocked):
            blocked = await blocked
        if blocked:
            message = str(blocked)
            return ToolObservation(
                call=call,
                error=message,
                error_info=ToolError(
                    code="TOOL_BLOCKED", message=message, retryable=False
                ),
            )
    for attempt in range(1, retry_attempts + 1):
        try:
            if pacing is not None:
                async with pacing.slot(tool.name):
                    output = await execute_tool(tool, call.args, resources=resources)
            else:
                output = await execute_tool(tool, call.args, resources=resources)
        except Exception as exc:  # noqa: BLE001 — a tool failure is an observation
            if pacing is not None:
                pacing.record(tool.name, ok=False)
            return ToolObservation(
                call=call,
                error=f"{type(exc).__name__}: {exc}",
                attempts=attempt,
            )
        retryable = output.error_info is not None and output.error_info.retryable
        if retryable and attempt < retry_attempts:
            await asyncio.sleep(retry_delay * (2 ** (attempt - 1)))
            continue
        if pacing is not None:
            pacing.record(tool.name, ok=output.ok)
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
    tool_guard: ToolGuard | None = None,
    pacing: ToolPacing | None = None,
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
                            tool_guard=tool_guard,
                            pacing=pacing,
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
                    tool_guard=tool_guard,
                    pacing=pacing,
                )
            )
    return out


def _as_message(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": json.dumps(call.args)},
    }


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


__all__ = [
    "_execute",
    "_execute_one",
    "_execution_batches",
    "_observation",
]
