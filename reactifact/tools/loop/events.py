"""Typed lifecycle events emitted by `ToolLoop`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar

from ...providers.contracts import ToolCallDelta
from ..native import ToolCall
from .models import BudgetSource, ToolLoopStopReason


def _call_dict(call: ToolCall) -> dict[str, Any]:
    return call.model_dump()


def _delta_dict(delta: ToolCallDelta) -> dict[str, Any]:
    return asdict(delta)


@dataclass
class RoundStarted:
    round: int
    kind: ClassVar[str] = "round_start"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {"round": self.round}

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class RoundEnded:
    round: int
    finish_reason: str | None = None
    text: str = ""
    tool_calls: list[str] = field(default_factory=list)
    kind: ClassVar[str] = "round_end"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "finish_reason": self.finish_reason,
            "text": self.text,
            "tool_calls": list(self.tool_calls),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class ToolCallsReady:
    round: int
    calls: list[ToolCall] = field(default_factory=list)
    kind: ClassVar[str] = "tool_calls"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {"round": self.round, "calls": list(self.calls)}

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "round": self.round,
            "calls": [_call_dict(call) for call in self.calls],
        }


@dataclass
class TextDelta:
    text: str
    round: int
    kind: ClassVar[str] = "llm_delta"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {"text": self.text, "round": self.round}

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class ReasoningDelta:
    reasoning: str
    round: int
    kind: ClassVar[str] = "reasoning_delta"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {"reasoning": self.reasoning, "round": self.round}

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class ToolCallDeltaEvent:
    round: int
    index: int
    call_id: str
    delta: ToolCallDelta
    kind: ClassVar[str] = "tool_call_delta"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        return {
            "delta": self.delta,
            "round": self.round,
            "index": self.index,
            "call_id": self.call_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "round": self.round,
            "index": self.index,
            "call_id": self.call_id,
            "delta": _delta_dict(self.delta),
        }


@dataclass
class ToolCallStarted:
    round: int
    call_id: str
    tool: str
    target_tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    message: str = ""
    phase: ClassVar[str] = "start"
    kind: ClassVar[str] = "tool_call"

    @property
    def progress_message(self) -> str:
        return self.message or f"Calling tool '{self.tool}'…"

    def to_payload(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "tool": self.tool,
            "target_tool": self.target_tool,
            "args": self.args,
            "phase": self.phase,
            "round": self.round,
            "call_id": self.call_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class ToolResultReady:
    round: int
    call_id: str
    tool: str
    target_tool: str = ""
    ok: bool = True
    error: bool = False
    chars: int = 0
    message: str = ""
    phase: ClassVar[str] = "end"
    kind: ClassVar[str] = "tool_result"

    @property
    def progress_message(self) -> str:
        if self.message:
            return self.message
        if self.error:
            return f"Tool '{self.tool}' failed"
        return f"Tool '{self.tool}' returned {self.chars} chars"

    def to_payload(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "tool": self.tool,
            "target_tool": self.target_tool,
            "phase": self.phase,
            "ok": self.ok,
            "error": self.error,
            "chars": self.chars,
            "round": self.round,
            "call_id": self.call_id,
        }

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class ObservationsFolded:
    round: int
    folded: int
    kept: int
    chars_before: int
    chars_after: int
    tools: list[str] = field(default_factory=list)
    message: str = ""
    kind: ClassVar[str] = "observations_folded"

    @property
    def progress_message(self) -> str:
        return self.message or f"Compacted {self.folded} older tool observation(s)"

    def to_payload(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "round": self.round,
            "folded": self.folded,
            "kept": self.kept,
            "chars_before": self.chars_before,
            "chars_after": self.chars_after,
            "tools": list(self.tools),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


@dataclass
class FinalAnswer:
    text: str
    stop_reason: ToolLoopStopReason = "completed"
    budget_source: BudgetSource | None = None
    fallback: bool = False
    budget: bool = False
    kind: ClassVar[str] = "final"

    @property
    def progress_message(self) -> str:
        return self.kind

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "text": self.text,
            "stop_reason": self.stop_reason,
            "budget_source": self.budget_source,
        }
        if self.fallback:
            payload["fallback"] = True
        if self.budget:
            payload["budget"] = True
        return payload

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.to_payload()}


ToolLoopEvent = (
    RoundStarted
    | RoundEnded
    | ToolCallsReady
    | TextDelta
    | ReasoningDelta
    | ToolCallDeltaEvent
    | ToolCallStarted
    | ToolResultReady
    | ObservationsFolded
    | FinalAnswer
)

#: Per-run/typed listener for `ToolLoop` events (sync or async).
ToolLoopEventListener = Callable[[ToolLoopEvent], Any]

__all__ = [
    "FinalAnswer",
    "ObservationsFolded",
    "ReasoningDelta",
    "RoundEnded",
    "RoundStarted",
    "TextDelta",
    "ToolCallDeltaEvent",
    "ToolCallStarted",
    "ToolCallsReady",
    "ToolLoopEvent",
    "ToolLoopEventListener",
    "ToolResultReady",
]
