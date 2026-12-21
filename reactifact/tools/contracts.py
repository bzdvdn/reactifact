"""Tool results and trace records."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ToolError(BaseModel):
    """Typed tool failure — the structured half of `ToolOutput.error`.

    `error` stays a plain string for backward compatibility; `error_info` lets
    a caller branch on `code`/`retryable` instead of parsing a message. A
    `ToolOutput.failed(ToolError(...))` sets both.
    """

    code: str = ""
    message: str = ""
    retryable: bool = False

    def __str__(self) -> str:
        return self.message or self.code or "tool failed"


class ToolRun(BaseModel):
    """One tool execution recorded for a trace span (`AgentSpan.tools`).

    `ToolUse`/`run_tool_loop` open a per-task run log via `begin_tool_runs()`;
    the runtime attaches it to the agent span. Args are deliberately not
    recorded (they may carry secrets); name/latency/status/size is enough to
    spot a slow or failing tool.
    """

    tool: str
    latency_ms: float = 0.0
    ok: bool = True
    error: str | None = None
    chars: int = 0
    #: Tool arguments, recorded only when `RuntimeResources(record_tool_args=
    #: True)` (and scrubbed through `resources.redactor` when configured).
    args: dict[str, Any] | None = None
    #: Wall-clock start, so exporters can place the call on a timeline even
    #: when tools ran in parallel.
    started_at: datetime | None = None
    #: The produce that executed the tool (empty for a direct call outside a
    #: produce), so the UI can group calls by produce.
    produce: str = ""
    #: The returned text, redacted/truncated by the trace policy (`None` on a
    #: failure or when output recording is disabled).
    output: str | None = None


class ToolOutput(BaseModel):
    """Tool execution result. `error` is set on failure (not an exception).

    `text`/`data` stay the full result for application logic and
    `ToolObservation`. `llm_text`/`llm_data` are an optional compact
    representation used only when feeding the result back to an LLM; a tool
    subclass can also override `Tool.compact_for_model(data)`.
    """

    text: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    #: Structured failure details (code/retryable). `error` mirrors the
    #: message when this is set, so existing string-based callers keep working.
    error_info: ToolError | None = None
    #: Optional compact text for the model transcript (overrides `data`).
    llm_text: str | None = None
    #: Optional compact JSON-serializable payload for the model transcript.
    llm_data: Any = None
    #: Real target tool name when a wrapper tool (`invoke_tool`) executed
    #: another tool; loops use it for observations/events/trace lookup while
    #: keeping the original `tool_call_id`.
    invoked_tool: str = ""

    @classmethod
    def failed(cls, error: ToolError) -> ToolOutput:
        """Builds a failure result from a `ToolError`."""
        return cls(error=str(error), error_info=error)

    @property
    def ok(self) -> bool:
        return not (self.error or self.error_info)


def model_output_text(output: ToolOutput, tool: Any | None = None) -> str:
    """The representation of a successful `ToolOutput` shown to an LLM.

    Precedence: `llm_text`, then `llm_data` JSON, then
    `tool.compact_for_model(output.data)` when it returns a string, then the
    full `text`/`data` fallback. This never mutates the full result.
    """
    if output.llm_text is not None:
        return output.llm_text
    if output.llm_data is not None:
        return json.dumps(output.llm_data, ensure_ascii=False, default=str)
    compact = getattr(tool, "compact_for_model", None)
    if callable(compact):
        compacted = compact(output.data)
        if compacted is not None:
            return str(compacted)
    if output.text:
        return output.text
    return json.dumps(output.data, ensure_ascii=False, default=str)


def truncate_text(text: str, limit: int | None) -> str:
    """Caps model-facing text with an explicit truncation marker."""
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]}\n…[truncated {len(text) - limit} chars]"


__all__ = [
    "ToolError",
    "ToolOutput",
    "ToolRun",
    "model_output_text",
    "truncate_text",
]
