"""The turn fixpoint loop (generation → commit → next generation)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .._env import dev_mode
from ..budget import RunOutcome
from ..decisions import build_decision
from ..events import Event, EventType
from ..logging import get_logger
from ..pipeline.schedule import Stage

if TYPE_CHECKING:
    from .runtime import Runtime


logger = get_logger("reactifact.runtime")


def _stage_events(runtime: Runtime, stage: Stage) -> list[Event]:
    """Pending events that at least one agent in `stage` can consume."""
    return [
        event
        for event in runtime.context.pending_events()
        if any(
            binding.matching_triggers(event, runtime.context)
            for binding in stage.bindings
        )
    ]


def _wake_events(
    runtime: Runtime,
    stage: Stage,
    baseline: set[tuple[str, int]],
    turn_ids: set[str],
) -> list[Event]:
    """Synthetic events for artifacts a stage consumes.

    A stage boundary is an eligibility filter, not an event reset: an artifact
    produced earlier may have had its creation event consumed by an earlier
    stage. The wake pass lets this stage's agents see the current state once,
    while the normal pending-event queue still feeds newly produced artifacts.
    """
    if stage.wake == "events":
        return []
    pending = runtime.context.pending_events()
    pending_ids = {event.artifact_id for event in pending}
    events: list[Event] = []
    seen: set[tuple[str, type]] = set()
    for binding in stage.bindings:
        specs = binding.consumes
        if not specs:
            specs = [
                consume
                for step in binding.steps or ()
                for consume in (step.wake_specs() or ())
            ]
        for consume in specs:
            artifact_type = consume.artifact_type
            if artifact_type is None:
                continue
            if EventType.ARTIFACT_CREATED in consume.event_types:
                event_type = EventType.ARTIFACT_CREATED
            elif consume.event_types:
                event_type = consume.event_types[0]
            else:
                continue
            for artifact in runtime.context.list_artifacts(artifact_type):
                if artifact.id in pending_ids:
                    continue
                # Only artifacts created or updated during this turn wake a
                # stage: a repeated run on the same context must stay quiescent
                # instead of re-processing last turn's artifacts.
                if (
                    stage.wake == "turn"
                    and (artifact.id, artifact.version) in baseline
                    and artifact.id not in turn_ids
                ):
                    continue
                key = (artifact.id, type(artifact.data))
                if key in seen:
                    continue
                event = Event(event_type, type(artifact.data), artifact.id)
                if binding.matching_triggers(event, runtime.context):
                    seen.add(key)
                    events.append(event)
    return events


def _merge_events(*groups: list[Event]) -> list[Event]:
    seen: set[tuple[str, EventType]] = set()
    merged: list[Event] = []
    for group in groups:
        for event in group:
            key = (event.artifact_id, event.type)
            if key in seen:
                continue
            seen.add(key)
            merged.append(event)
    return merged


def _reopen_stage(
    runtime: Runtime, stages: tuple[Stage, ...], current_index: int
) -> int | None:
    """The earliest earlier stage that opted into re-entry, if any."""
    for index in range(current_index):
        stage = stages[index]
        if stage.reopen and _stage_events(runtime, stage):
            return index
    return None


async def _run_stage(
    runtime: Runtime,
    stage: Stage,
    limit: int,
    baseline: set[tuple[str, int]],
    turn_ids: set[str],
) -> int:
    """Run one stage to quiescence, leaving later stages' events pending."""
    runtime._trace.decision(build_decision("stage_enter", detail={"stage": stage.name}))
    total = 0
    startup = _wake_events(runtime, stage, baseline, turn_ids)
    first = True
    while (
        runtime._generation < limit
        and not runtime._stop_requested.is_set()
        and not runtime._budget_exhausted()
    ):
        events = _stage_events(runtime, stage)
        if first:
            events = _merge_events(startup, events)
            first = False
        if not events:
            # No stage agent matches the pending events; outbox work is not
            # stage-scoped, so drain it once and let the next stage start.
            if runtime._outbox.has_pending_actions():
                total += await runtime._arun_once_impl(
                    bindings=stage.bindings, events=[]
                )
            break
        total += await runtime._arun_once_impl(bindings=stage.bindings, events=events)
    runtime._trace.decision(
        build_decision("stage_settled", detail={"stage": stage.name})
    )
    return total


def _tail_stage(runtime: Runtime, stages: tuple[Stage, ...]) -> Stage | None:
    """A final stage for runtime agents no stage names.

    `Runtime(agents=...)` is the dispatch contract: an agent passed there must
    run even when a `StagedSchedule` only names some of them. Chat-owned agents
    (e.g. `ChatMemory`) and adapter additions land here. Coverage is by name so
    a callable `agents=` factory returning fresh instances is not duplicated.
    """
    covered = {binding.name for stage in stages for binding in stage.bindings}
    extras = [binding for binding in runtime.bindings if binding.name not in covered]
    if not extras:
        return None
    used = {stage.name for stage in stages}
    name, suffix = "extras", 1
    while name in used:
        suffix += 1
        name = f"extras_{suffix}"
    if dev_mode():
        logger.warning(
            "agents are not covered by a stage; running them in the %r tail stage",
            name,
            extra={"bindings": [binding.name for binding in extras]},
        )
    return Stage(name, extras, wake="turn")


async def run_stages(runtime: Runtime, stages: tuple[Stage, ...], limit: int) -> int:
    """Run a staged plan: each stage to quiescence, then advance.

    Events that match only a later stage stay in the context queue. Events a
    stage consumes are gone; the next stage wakes on the artifacts that stage
    produced (or on its own pending events). `Stage.reopen=True` lets a later
    event re-enter an earlier stage, bounded by the turn's generation limit.
    Runtime agents not named by any stage run in a final `extras` stage.
    """
    tail = _tail_stage(runtime, stages)
    if tail is not None:
        stages = (*stages, tail)
    baseline = {
        (artifact.id, artifact.version) for artifact in runtime.context.list_artifacts()
    }
    # Artifacts whose creation events were queued when the turn started are
    # still "this turn" even though they predate `run_stages` (a Chat seed is
    # created just before `arun`). Later stages must be able to see them even
    # when an earlier stage consumed their events.
    turn_ids = {event.artifact_id for event in runtime.context.pending_events()}
    total = 0
    index = 0
    while index < len(stages):
        if runtime._stop_requested.is_set():
            runtime.outcome = RunOutcome.STOPPED
            break
        if runtime._budget_exhausted() or runtime._generation >= limit:
            break
        total += await _run_stage(runtime, stages[index], limit, baseline, turn_ids)
        if runtime._stop_requested.is_set():
            runtime.outcome = RunOutcome.STOPPED
            break
        if runtime._budget_exhausted() or runtime._generation >= limit:
            break
        reopened = _reopen_stage(runtime, stages, index)
        if reopened is not None:
            index = reopened
            continue
        index += 1

    if (
        runtime.outcome == RunOutcome.COMPLETED
        and runtime._generation >= limit
        and runtime.context.pending_events()
    ):
        runtime.outcome = RunOutcome.ITERATIONS_EXHAUSTED
    return total


async def run_generations(runtime: Runtime, limit: int) -> int:
    """Run generations until quiescence, stop, budget exhaustion or `limit`."""
    total_runs = 0
    for _ in range(limit):
        if runtime._stop_requested.is_set():
            runtime.outcome = RunOutcome.STOPPED
            break
        if runtime._budget_exhausted():
            break
        runs = await runtime._arun_once_impl()
        total_runs += runs
        # Continue while the context is not quiescent: a generation that ran
        # no agent can still have left outbox work (or events emitted by the
        # drain) that the next generation must drain (§42).
        if runs == 0 and not runtime._has_pending_work():
            break
    else:
        if runtime.outcome == RunOutcome.COMPLETED:
            runtime.outcome = RunOutcome.ITERATIONS_EXHAUSTED
    return total_runs


__all__ = ["run_generations", "run_stages"]
