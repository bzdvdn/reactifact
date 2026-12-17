"""Live events emitted by `ScenarioLab` while a scenario is running.

The finished `RunTrace`/`ScenarioResult` remains the source of truth; these
events exist so a long scenario can report an isolated agent/tool error as it
happens instead of waiting for `ScenarioResult.explain()`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ScenarioEvent:
    """One live event from a scenario turn.

    `kind` is one of `turn_start`, `turn_end`, `agent_start`, `agent_end`,
    `agent_retry`, `tool_end`. `error` is a formatted string (type + message),
    and `data` carries small, JSON-friendly details such as tool/operation
    counts. `agent` is the executed `Group.name` (the same value recorded on
    trace spans); the `agent_*` kinds mirror the `RunTrace`/`RunEvent`
    vocabulary.
    """

    kind: str
    agent: str = ""
    step: str = ""
    tool: str = ""
    ok: bool = True
    error: str = ""
    latency_ms: float = 0.0
    data: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        """One-line human-readable form for console reporters."""
        if self.kind == "turn_start":
            return "turn started"
        if self.kind == "turn_end":
            return (
                f"turn {self.data.get('outcome', 'finished')} "
                f"in {self.latency_ms:.1f} ms"
            )
        if self.kind == "agent_start":
            return f"→ agent {self.agent}"
        if self.kind == "agent_retry":
            attempt = self.data.get("attempt", "?")
            return f"! agent {self.agent} retry {attempt}: {self.error}"
        if self.kind == "agent_end":
            if self.error:
                return (
                    f"! agent {self.agent} failed after "
                    f"{self.latency_ms:.1f} ms: {self.error}"
                )
            return f"✓ agent {self.agent} ({self.latency_ms:.1f} ms)"
        if self.kind == "tool_end":
            if self.error:
                return (
                    f"! tool {self.tool} failed after "
                    f"{self.latency_ms:.1f} ms: {self.error}"
                )
            return f"✓ tool {self.tool} ({self.latency_ms:.1f} ms)"
        return self.kind


EventCallback = Callable[[ScenarioEvent], None]

_EVENT_SINK: ContextVar[EventCallback | None] = ContextVar(
    "reactifact_scenario_event_sink", default=None
)


def set_event_sink(sink: EventCallback | None) -> Token[EventCallback | None]:
    """Installs a process/task-local event sink (used by the CLI)."""
    return _EVENT_SINK.set(sink)


def reset_event_sink(token: Token[EventCallback | None]) -> None:
    _EVENT_SINK.reset(token)


def current_event_sink() -> EventCallback | None:
    return _EVENT_SINK.get()


__all__ = [
    "EventCallback",
    "ScenarioEvent",
    "current_event_sink",
    "reset_event_sink",
    "set_event_sink",
]
