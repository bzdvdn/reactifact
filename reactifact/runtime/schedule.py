"""Execution schedules used by ``Runtime`` and compiled Flows."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ..runtime import Runtime

WakeMode = Literal["turn", "context", "events"]


@dataclass(frozen=True, init=False)
class Stage:
    """One staged execution phase with a quiescence barrier."""

    name: str
    groups: tuple[Any, ...]
    reopen: bool
    wake: WakeMode

    def __init__(
        self,
        name: str,
        groups: Sequence[Any],
        reopen: bool = False,
        wake: WakeMode = "turn",
    ) -> None:
        if not name:
            raise ValueError("Stage.name must be a non-empty string")
        if wake not in ("turn", "context", "events"):
            raise ValueError("Stage.wake must be 'turn', 'context' or 'events'")
        resolved = list(groups)
        if not resolved:
            raise ValueError(f"Stage {name!r} needs at least one group")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "groups", tuple(resolved))
        object.__setattr__(self, "reopen", reopen)
        object.__setattr__(self, "wake", wake)


@runtime_checkable
class Schedule(Protocol):
    """A turn runner used by ``Runtime`` after the turn budget is started."""

    async def run(self, runtime: Runtime, max_iterations: int) -> int: ...


@dataclass(frozen=True)
class ReactiveSchedule:
    """The default: run the runtime's fixpoint loop over every agent."""

    async def run(self, runtime: Runtime, max_iterations: int) -> int:
        from ..runtime.loop import run_generations

        return await run_generations(runtime, max_iterations)


@dataclass(frozen=True, init=False)
class StagedSchedule:
    """Run stages in order, each to quiescence, with optional re-entry."""

    stages: tuple[Stage, ...]

    def __init__(self, stages: Sequence[Stage]) -> None:
        resolved = tuple(stages)
        if not resolved:
            raise ValueError("StagedSchedule needs at least one Stage")
        names = [stage.name for stage in resolved]
        if len(names) != len(set(names)):
            raise ValueError("StagedSchedule stage names must be unique")
        object.__setattr__(self, "stages", resolved)

    async def run(self, runtime: Runtime, max_iterations: int) -> int:
        from ..runtime.loop import run_stages

        return await run_stages(runtime, self.stages, max_iterations)


__all__ = [
    "ReactiveSchedule",
    "Schedule",
    "Stage",
    "StagedSchedule",
    "WakeMode",
]
