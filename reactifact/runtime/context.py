"""Per-execution contextvars shared by the native runtime and tools."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..artifacts import Artifact
from ..context import Context
from ..effects import Effects
from ..events import Event
from ..invocation import Invocation

if TYPE_CHECKING:
    from ..interaction import Progress
    from ..request import CurrentRequest

_produce_runs: ContextVar[list[tuple[str, int, float, datetime]] | None] = ContextVar(
    "reactifact_produce_runs", default=None
)
_ACTIVE_CONTEXT: ContextVar[Context | None] = ContextVar(
    "reactifact_step_context", default=None
)
_ACTIVE_INVOCATION: ContextVar[StepInvocation | None] = ContextVar(
    "reactifact_step_invocation", default=None
)


def begin_produce_runs() -> Token[Any]:
    """Open the per-task produce-run log."""
    return _produce_runs.set([])


def produce_runs() -> list[tuple[str, int, float, datetime]]:
    """Produce runs recorded for the current task (empty if none)."""
    value = _produce_runs.get()
    return value if value is not None else []


def record_produce_run(
    name: str, operations: int, latency_ms: float, started_at: datetime
) -> None:
    """Append one completed step/produce run to the current task's log."""
    log = _produce_runs.get()
    if log is not None:
        log.append((name, operations, latency_ms, started_at))


def end_produce_runs(token: Token[Any]) -> None:
    _produce_runs.reset(token)


def current_step_context() -> Context | None:
    """The Context of the node/tool currently running, or ``None``."""
    return _ACTIVE_CONTEXT.get()


def set_step_context(context: Context | None) -> Token[Any]:
    return _ACTIVE_CONTEXT.set(context)


def reset_step_context(token: Token[Any]) -> None:
    _ACTIVE_CONTEXT.reset(token)


def current_step_invocation() -> StepInvocation | None:
    """The invocation of the node/step currently running, or ``None``."""
    return _ACTIVE_INVOCATION.get()


def set_step_invocation(call: StepInvocation | None) -> Token[Any]:
    return _ACTIVE_INVOCATION.set(call)


def reset_step_invocation(token: Token[Any]) -> None:
    _ACTIVE_INVOCATION.reset(token)


@dataclass(frozen=True, slots=True)
class StepInvocation:
    """The runtime view of one node/step invocation."""

    context: Context
    inputs: list[Artifact[Any]]
    event: Event | None = None
    trigger: Artifact[Any] | None = None
    scope: Any = None
    cursor: dict[type, dict[str, int]] = field(default_factory=dict)
    used: list[Artifact[Any]] = field(default_factory=list)
    resolved_params: dict[str, list[Artifact[Any]]] = field(default_factory=dict)
    invocation: Invocation | None = None

    @property
    def effects(self) -> Effects:
        """The produce-scoped effects slot (raises outside a run)."""
        from ..effects import current_effects

        slot = current_effects()
        if slot is None:
            raise RuntimeError(
                "StepInvocation.effects is only available while the runtime "
                "executes this produce — write effects inside the node, "
                "not before it."
            )
        return slot

    @property
    def progress(self) -> Progress:
        """Progress collaborator bound to this call's context."""
        from ..interaction import Progress

        return Progress(self.context.announce)

    @property
    def request(self) -> CurrentRequest:
        """The active turn's request mapping (`Runtime.arun(request=...)`)."""
        from ..request import current_request

        return current_request()


__all__ = [
    "StepInvocation",
    "begin_produce_runs",
    "current_step_context",
    "current_step_invocation",
    "end_produce_runs",
    "produce_runs",
    "record_produce_run",
    "reset_step_context",
    "reset_step_invocation",
    "set_step_context",
    "set_step_invocation",
]
