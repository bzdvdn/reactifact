"""Data models and hook protocols for the tool loop."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from ..base import Tool
from ..contracts import ToolError, ToolOutput
from ..native import ToolCall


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


#: Why the loop stopped.
ToolLoopStopReason = Literal[
    "completed", "max_rounds", "budget", "provider_error", "fallback"
]

#: Which budget limit stopped a `stop_reason="budget"` run.
BudgetSource = Literal["tool_calls", "seconds", "tokens", "cost"]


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
    #: Human-readable failure detail, set for `provider_error` and budget
    #: stops when no text was returned.
    error: str | None = None
    #: Which limit caused `stop_reason="budget"` (`None` otherwise).
    budget_source: BudgetSource | None = None
    #: Last non-empty assistant text observed during the run (useful as a
    #: preview when `final_answer_on_budget` skips the forced final call).
    last_assistant_text: str = ""

    @property
    def tools_used(self) -> list[str]:
        return [obs.name for obs in self.observations]


#: Optional policy hook deciding whether a tool call may execute; return a
#: non-empty reason string to block it, or `None` to allow it. May be async.
ToolGuard = Callable[[Tool, ToolCall], str | None | Awaitable[str | None]]

#: Optional hook to rewrite/prune the OpenAI-format history after a round's
#: tool messages are appended. Receives the mutable history, all observations
#: so far and the 1-based round number; may be async.
HistoryPolicy = Callable[[list[dict[str, Any]], list[ToolObservation], int], Any]

#: Event name + payload; the same payload also goes to `Context.announce`.
OnToolLoopEvent = Callable[[str, dict[str, Any]], Any]


__all__ = [
    "BudgetSource",
    "HistoryPolicy",
    "OnToolLoopEvent",
    "ToolGuard",
    "ToolLoopResult",
    "ToolLoopStopReason",
    "ToolObservation",
]
