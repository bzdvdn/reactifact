"""`Group`: the single authoring and scheduling group.

A `Group` owns its steps, its policy (retry/timeout/fallback) and the
artifacts that wake it (`on=` / `Consume`). `Pipeline.on(...)` always requires an
explicit `on=...`; the low-level constructor can also clone another
group or wrap a single step, which is what `Runtime(steps=...)` and
imperative subclasses need. `Agent` remains as a compatibility alias.
"""

from __future__ import annotations

import asyncio
import copy
import time
from abc import ABC
from collections.abc import Callable, Sequence
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from types import FunctionType
from typing import Any, Self, cast

from ..artifacts import Artifact, ArtifactConflict, ArtifactType
from ..authz import AuthorizationError
from ..consume import Consume, CorrelatedConsume
from ..context import Context
from ..decisions import record_decision
from ..effects import Effects, current_effects
from ..events import Event, EventType
from ..guardrails import GuardrailViolation
from ..invocation import current_invocation
from ..patches import Create, Link, Patch
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM
from ..step.core import Step, _scope_matches, _scope_value
from ..step.invocation import (
    StepInvocation,
    reset_step_context,
    reset_step_invocation,
    set_step_context,
    set_step_invocation,
)
from ..step.resolve import invoke_step
from ..tools import reset_current_produce, set_current_produce
from ..triggers import Trigger
from .reaction import StepReaction, normalize_reactions

#: Per-task log of the produces that ran for the current agent execution:
#: ``(produce_class_name, operations_authored, latency_ms, started_at)``. ``Runtime._execute``
#: opens it (and later records the span), ``Group.execute`` appends — a
#: contextvar so concurrent executions sharing one ``Group`` instance never race.
_produce_runs: ContextVar[list[tuple[str, int, float, datetime]] | None] = ContextVar(
    "reactifact_produce_runs", default=None
)


def begin_produce_runs() -> Token[Any]:
    """Opens the per-task produce-run log (see ``_produce_runs``)."""
    return _produce_runs.set([])


def produce_runs() -> list[tuple[str, int, float, datetime]]:
    """The produce runs recorded for the current task (empty if none)."""
    return _produce_runs.get() or []


def end_produce_runs(token: Token[Any]) -> None:
    _produce_runs.reset(token)


def _is_gated_input(step: Step, artifact: Artifact[Any]) -> bool:
    """Whether `artifact` is an input that gates this step (wake-eligible)."""
    for consume in step.gate_specs() or ():
        if isinstance(consume, CorrelatedConsume):
            part_type = type(artifact.data)
            if part_type not in consume.require:
                continue
            condition = consume.require_conditions.get(part_type)
            if condition is None or condition(artifact.data):
                return True
            continue
        artifact_type = consume.artifact_type
        if artifact_type is None:
            continue
        if consume.include_subclasses:
            type_matches = isinstance(artifact.data, artifact_type)
        else:
            type_matches = type(artifact.data) is artifact_type
        if type_matches and consume.matches(artifact):
            return True
    return False


def _provenance_inputs(step: Step, call: StepInvocation) -> list[Artifact[Any]]:
    """The resolved inputs provenance may point at.

    A step that declares gating inputs (`Select` with `gate=True`, the default,
    or a `StepReaction`) is linked to what actually caused it to run: the
    trigger plus those gated inputs. With a reaction, every other typed
    parameter is ambient context and needs an explicit `link`/`Relate` to
    appear in the graph.

    A step whose inputs are *all* read-only (a fan-in/compose step woken by a
    separate `Consume`) has no gating input to narrow to, so every resolved
    input is its data dependency.
    """
    gated = step.gate_specs() or ()
    if not gated:
        return list(call.used)
    inputs: list[Artifact[Any]] = []
    trigger_id = call.trigger.id if call.trigger is not None else None
    for artifact in call.used:
        if artifact.id == trigger_id or _is_gated_input(step, artifact):
            inputs.append(artifact)
    return inputs


def _apply_provenance(
    step: Step,
    call: StepInvocation,
    slot: Effects,
    start: int,
) -> None:
    """Links artifacts this step created to the inputs that woke it.

    Declared via ``@step(provenance=...)``; the relation points from the new
    artifact to each gating input (and the trigger), matching the direction of
    ``calculated_from``/``supported_by``. Read-only inputs are skipped: they
    are context, not cause. An explicit link between the same pair is left
    alone, so hand-written provenance always wins.
    """
    if not call.used or not step.provenance:
        return
    relation = (
        str(step.provenance) if isinstance(step.provenance, str) else DERIVED_FROM
    )
    operations = slot.operations[start:]
    created = [
        op for op in operations if isinstance(op, Create) and (op.id or op.artifact_id)
    ]
    if not created:
        return
    inputs = _provenance_inputs(step, call)
    explicit = {
        (op.artifact_id, op.target_id) for op in operations if isinstance(op, Link)
    }
    for op in created:
        source_id = op.id or op.artifact_id
        assert source_id is not None
        for artifact in inputs:
            if artifact.id == source_id or (source_id, artifact.id) in explicit:
                continue
            slot.operations.append(Link(source_id, relation, artifact.id))


class Group(ABC):  # noqa: B024 — interface without abstract methods, run() has a default
    """A group of steps plus the artifacts that wake it.

    `Group` is the single group type: steps, policy (retry/timeout/fallback)
    and the wake contract live on one object. `on=` accepts an artifact type,
    a `Select[T]` filter or a `Consume`. `Pipeline.on(...)` creates one from a
    step or `steps=[...]`.
    Steps that react to different artifacts use `StepReaction`:
    `Group(steps=[StepReaction(scout, on=Question), ...])`, or the equivalent
    `group.step(step, on=...)`. A reaction narrows one step; the group itself
    keeps a single wake contract.
    The constructor also accepts a single unit -- a `Step`, a `StepReaction`
    or another `Group` (cloned with overridden `on=`) -- so
    `Runtime(steps=[...])` and imperative subclasses keep working.

    If `run` is not overridden, the group calls every step and lets the
    runtime compile their effects into one commit. A failed group may
    declare `fallback=` (one `Step`) and `fallback_on`/`fallback_skip`; it runs
    after retries in a fresh effects slot, so the failed attempt's effects
    never commit.
    """

    name: str = ""
    #: Compatibility view of the wake contract; prefer `on` in new code.
    consumes: list[Consume] = []
    #: The steps this group runs. `StepReaction` entries in `steps=` are
    #: flattened on construction: each becomes a step copy plus its own gate.
    steps: Sequence[Step] | None = None
    #: Declarative capability labels (§25), consumed by the adaptive policy.
    capabilities: tuple[str, ...] = ()
    #: Explicit trigger override — for the *imperative* style (`Group`
    #: subclass overriding `run()` directly, no `consumes`/`steps` at all,
    #: see `run()`'s own docstring). That style never calls
    #: `_collect_inputs()`, so `Consume` has nothing to attach to; `triggers`
    #: is the only way such a group says when to wake up. For the
    #: declarative style (`consumes`/`steps`, the common case), leave this
    #: unset — `triggers` auto-derives from `consumes` instead, and a
    #: `Consume` that should feed inputs without also waking the agent uses
    #: `Consume(..., wakes=False)` rather than a second, hand-maintained list.
    triggers: list[Trigger] = []
    # Run priority within a single generation: lower value runs earlier.
    # Useful for "finishers"/evaluators that logically run last (§24).
    priority: int = 0
    # Max parallel executions of this agent within a generation. Leave None for
    # the runtime default (max_concurrency). Use it to throttle LLM-bound
    # producers (rate limits) independently of cheap I/O (file reads).
    concurrency_limit: int | None = None
    #: Retry policy for this agent's execution (class or instance level).
    #: A retry gets a fresh `Effects` slot; only the successful patch commits.
    retry: RetryPolicy | None = None
    #: Hard per-execution deadline, in seconds. The runtime cancels the agent
    #: when it passes; `asyncio.TimeoutError` then follows the retry policy.
    timeout: float | None = None
    #: Whether the runtime auto-schedules this agent from matching events.
    #: `False` keeps it out of reactive scheduling (run it explicitly).
    wakes: bool | Callable[[Event, Context | None], bool] = True
    #: Optional fallback step run after the group's retries are exhausted.
    #: It writes into a fresh effects slot; the failed attempt's effects are
    #: already discarded by the runtime.
    fallback_step: Step | None = None
    #: Exception types that may trigger `fallback_step`.
    fallback_on: tuple[type[BaseException], ...] = (Exception,)
    #: Exception types that must never be degraded to a fallback artifact.
    fallback_skip: tuple[type[BaseException], ...] = (
        AuthorizationError,
        GuardrailViolation,
        ArtifactConflict,
    )

    def __new__(cls, unit: Any = None, *args: Any, **kwargs: Any) -> Self:
        # A group wraps another group; wrapping one clones it so callers can
        # override `consumes` without a second class (the pre-0.33 shape).
        if cls is Group and isinstance(unit, Group):
            clone = copy.copy(unit)
            if type(clone) is not Group:
                clone.__class__ = Group
            return cast("Self", clone)
        return super().__new__(cls)

    def __init__(
        self,
        unit: str | Step | StepReaction | Group | None = None,
        triggers: list[Trigger] | None = None,
        priority: int | None = None,
        *,
        name: str | None = None,
        steps: Sequence[Step | StepReaction] | None = None,
        on: Any | None = None,
        consumes: Any | None = None,
        wakes: bool | Callable[[Event, Context | None], bool] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> None:
        if consumes is not None:
            raise TypeError(
                "Group takes on=..., not consumes=; the constructor keyword was "
                "removed in 0.35 (use on=[...] or group.on)"
            )
        if isinstance(unit, Group) and unit is not self:
            self._adopt(
                unit,
                name=name,
                triggers=triggers,
                priority=priority,
                steps=steps,
                on=on,
                wakes=wakes,
                retry=retry,
                timeout=timeout,
                fallback=fallback,
                fallback_on=fallback_on,
                fallback_skip=fallback_skip,
                concurrency_limit=concurrency_limit,
                capabilities=(
                    tuple(capabilities) if capabilities is not None else None
                ),
            )
            return
        if isinstance(unit, str):
            if name is not None and name != unit:
                raise TypeError("Group got a positional name and name=")
            name = unit
            unit = None
        if isinstance(unit, StepReaction):
            if steps is not None:
                raise TypeError("Group takes one step unit or steps=, not both")
            steps = [unit]
            if name is None:
                name = unit.step.name or None
            unit = None
        if isinstance(unit, Step):
            if steps is not None:
                raise TypeError("Group takes one step unit or steps=, not both")
            steps = [unit]
            if name is None:
                name = unit.name or None
            unit = None
        if unit is not None:
            raise TypeError(
                "Group unit must be a Step, a StepReaction, another Group or None; "
                f"got {type(unit).__name__}"
            )

        self.name = name or self.name or self.__class__.__name__

        self.priority = (
            priority if priority is not None else getattr(self.__class__, "priority", 0)
        )
        self.retry = (
            retry if retry is not None else getattr(self.__class__, "retry", None)
        )
        self.timeout = (
            timeout if timeout is not None else getattr(self.__class__, "timeout", None)
        )
        if self.retry is not None and not isinstance(self.retry, RetryPolicy):
            raise TypeError("Group.retry must be a RetryPolicy or None")
        if self.timeout is not None and self.timeout <= 0:
            raise ValueError("Group.timeout must be > 0")

        declared_steps: list[Step] = []
        for base_cls in reversed(type(self).__mro__):
            for attr, value in vars(base_cls).items():
                if isinstance(value, Step) and getattr(type(self), attr, None) is value:
                    step_value = cast("Step", value)
                    bound = step_value.bind(self)
                    setattr(self, attr, bound)
                    declared_steps.append(bound)

        existing_steps = self.__dict__.get("steps")
        resolved: Sequence[Step | StepReaction] | None
        if steps is not None:
            resolved = steps
        elif existing_steps is not None:
            resolved = existing_steps
        else:
            resolved = getattr(self.__class__, "steps", None)
        self.steps = normalize_reactions(resolved)
        if declared_steps:
            self.steps = [*declared_steps, *(self.steps or [])]
        if self.steps is not None and not self.steps and type(self).run is Group.run:
            raise ValueError("Group requires at least one step")

        declared_name = name or self.name
        if not declared_name and self.steps:
            declared_name = self.steps[0].name
        self.name = declared_name or self.__class__.__name__

        #: Whether `on=`/`triggers=` came from the caller (vs derived from steps).
        #: `Group.step(...)` only re-derives a wake contract that is not explicit.
        self._explicit_wake = triggers is not None or bool(self.triggers)
        if triggers is not None:
            self.triggers = list(triggers)
        elif self.triggers:
            self.triggers = list(self.triggers)
        elif self.steps:
            # An unwrapped agent still wakes on its steps' reads.
            # `Pipeline.bind` replaces this with explicit `consumes`.
            self.triggers = self._generate_triggers_from_steps()
        else:
            self.triggers = []

        self.wakes = (
            wakes if wakes is not None else getattr(self.__class__, "wakes", True)
        )
        self.concurrency_limit = (
            concurrency_limit
            if concurrency_limit is not None
            else getattr(self.__class__, "concurrency_limit", None)
        )
        self.capabilities = (
            tuple(capabilities)
            if capabilities is not None
            else getattr(self.__class__, "capabilities", ())
        )

        self.fallback_step = (
            fallback
            if fallback is not None
            else getattr(self.__class__, "fallback_step", None)
        )
        if self.fallback_step is not None and not isinstance(self.fallback_step, Step):
            raise TypeError("Group.fallback must be a Step or None")
        self.fallback_on = tuple(
            fallback_on
            if fallback_on is not None
            else getattr(self.__class__, "fallback_on", (Exception,))
        )
        self.fallback_skip = tuple(
            fallback_skip
            if fallback_skip is not None
            else getattr(
                self.__class__,
                "fallback_skip",
                (AuthorizationError, GuardrailViolation, ArtifactConflict),
            )
        )
        self._validate_contracts()

        declared_consumes = (
            on if on is not None else getattr(self.__class__, "consumes", ())
        )
        if declared_consumes:
            specs = (
                Step._normalize_on(declared_consumes)
                if on is not None
                else Step._normalize_consumes(declared_consumes)
            )
        else:
            specs = None
        if specs:
            self.consumes = list(specs)
            self._explicit_wake = True
            self.triggers = [
                trigger for consume in specs for trigger in consume.to_triggers()
            ]
        else:
            self.consumes = list(self._reaction_consumes() or ())

    def _adopt(
        self,
        source: Group,
        *,
        name: str | None,
        triggers: list[Trigger] | None,
        priority: int | None,
        steps: Sequence[Step | StepReaction] | None,
        on: Any | None,
        wakes: bool | Callable[[Event, Context | None], bool] | None = None,
        retry: RetryPolicy | None,
        timeout: float | None,
        fallback: Step | None,
        fallback_on: Sequence[type[BaseException]] | None,
        fallback_skip: Sequence[type[BaseException]] | None,
        concurrency_limit: int | None,
        capabilities: tuple[str, ...] | None,
    ) -> None:
        """Clone `source` (same subclass, same `run`) and apply overrides."""
        if steps is not None:
            raise TypeError(
                "Group(unit, steps=...) is ambiguous: put the steps on the unit"
            )
        for attr, value in vars(source).items():
            setattr(self, attr, value)
        original_type = type(source)
        if original_type is not Group:
            for base in reversed(original_type.__mro__):
                if base in (Group, object):
                    continue
                for attr, value in vars(base).items():
                    if attr.startswith("__"):
                        continue
                    if isinstance(value, Step):
                        setattr(self, attr, value.bind(self))
                    elif isinstance(value, (FunctionType, staticmethod, classmethod)):
                        setattr(self, attr, value.__get__(self, Group))
        if name is not None:
            self.name = name
        if priority is not None:
            self.priority = priority
        if retry is not None:
            self.retry = retry
        if timeout is not None:
            self.timeout = timeout
        if wakes is not None:
            self.wakes = wakes
        if concurrency_limit is not None:
            self.concurrency_limit = concurrency_limit
        if capabilities is not None:
            self.capabilities = tuple(capabilities)
        if fallback is not None:
            self.fallback_step = fallback
        if fallback_on is not None:
            self.fallback_on = tuple(fallback_on)
        if fallback_skip is not None:
            self.fallback_skip = tuple(fallback_skip)
        if on is not None:
            specs = Step._normalize_on(on) or ()
            if not specs:
                raise ValueError("Group requires at least one Consume")
            self.consumes = list(specs)
            self._explicit_wake = True
            self.triggers = [
                trigger for consume in specs for trigger in consume.to_triggers()
            ]
        elif triggers is not None:
            self.triggers = list(triggers)
            self._explicit_wake = True
        self._validate_contracts()

    def _reaction_consumes(self) -> tuple[Consume, ...] | None:
        """The union of per-step reactions, when every step declares one."""
        steps = self.steps or ()
        if not steps:
            return None
        specs: list[Consume] = []
        for step in steps:
            override = getattr(step, "_gate_override", None)
            if override is None:
                return None
            specs.extend(override)
        return tuple(specs) or None

    def step(self, unit: Step | StepReaction, *, on: Any | None = None) -> Self:
        """Append one step to this group, optionally with its own `on=`.

        Builds the same group the constructor would, but reads as wiring:

        ```python
        research = Group(name="research")
        research.step(scout, on=Select[ResearchTurn].by_field("domain", "rag"))
        research.step(verify, on=Evidence)
        ```

        Alternatively pass a `StepReaction` directly. When the group has no
        explicit `on=` and every step carries a reaction, the group's wake
        contract becomes the union of those reactions.
        """
        if on is not None:
            if isinstance(unit, StepReaction):
                raise TypeError("Group.step takes on= or a StepReaction, not both")
            unit = StepReaction(unit, on)
        if not isinstance(unit, (Step, StepReaction)):
            raise TypeError(
                "Group.step expects a Step or a StepReaction, "
                f"got {type(unit).__name__}"
            )
        built = unit.build() if isinstance(unit, StepReaction) else unit
        self.steps = [*(self.steps or ()), built]
        if not self._explicit_wake:
            self.consumes = list(self._reaction_consumes() or ())
            self.triggers = self._generate_triggers_from_steps()
        return self

    def should_fallback(self, error: BaseException) -> bool:
        """Whether `error` may be degraded through `fallback`."""
        return (
            self.fallback_step is not None
            and isinstance(error, self.fallback_on)
            and not isinstance(error, self.fallback_skip)
        )

    async def run_fallback(self, context: Context, event: Event | None) -> None:
        """Runs the fallback step in the current effects slot.

        Called by `Runtime` after the normal attempts failed and their effects
        were discarded. The fallback is intentionally a single `Step`: a
        multi-step recovery belongs in an explicit group, not hidden here.
        """
        if self.fallback_step is None:
            return None
        fallback_group = Group(
            name=f"{self.name}:fallback",
            steps=[self.fallback_step],
        )
        await fallback_group.execute(context, event)

    def _generate_triggers_from_steps(self) -> list[Trigger]:
        """Derive the fallback wake set from the steps' gate contracts."""
        result: list[Trigger] = []
        for step in self.steps or ():
            specs = step.gate_specs() or step.wake_specs() or ()
            for consume in specs:
                result.extend(consume.to_triggers())
        return result

    def _validate_contracts(self) -> None:
        if self.steps is not None:
            for p in self.steps:
                if not isinstance(p, Step):
                    raise TypeError(
                        f"Group {self.name!r}: steps must contain Step or "
                        f"StepReaction instances, got {type(p)}"
                    )
        if self.fallback_step is not None and not isinstance(self.fallback_step, Step):
            raise TypeError(
                f"Group {self.name!r}: fallback must be a Step, "
                f"got {type(self.fallback_step)}"
            )

    def matches(self, event: Event, context: Context | None = None) -> bool:
        if callable(self.wakes):
            if not self.wakes(event, context):
                return False
        elif not self.wakes:
            return False
        return bool(self.matching_triggers(event, context))

    def matching_triggers(
        self, event: Event, context: Context | None = None
    ) -> list[Trigger]:
        """Every trigger that matches `event` — `matches()` is just
        `bool(...)` of this. `Runtime._arun_once_impl` uses the full list
        (not just the bool) to decide whether *every* matching trigger asks
        for debouncing (`Trigger.debounce`) before collapsing repeat events
        into one run."""
        return [trigger for trigger in self.triggers if trigger.matches(event, context)]

    def collect_inputs(self, context: Context) -> list[Artifact[Any]]:
        """Artifacts this agent consumes (or its steps' inputs when unwired)."""
        consumes = getattr(self, "consumes", None)
        if consumes:
            inputs: list[Artifact[Any]] = []
            for consume in consumes:
                inputs.extend(consume.collect(context))
            builder = context.resources.context_builder
            if builder is not None:
                inputs = builder.build(context, self, inputs)
            return inputs
        collected: list[Artifact[Any]] = []
        seen: set[str] = set()
        for step in self.steps or ():
            for artifact in step.collect_inputs(context):
                if artifact.id in seen:
                    continue
                seen.add(artifact.id)
                collected.append(artifact)
        return collected

    def as_units(self) -> list[Group]:
        """The agent itself, for source expansion in `Pipeline`/`Runtime`."""
        return [self]

    @property
    def produces(self) -> tuple[ArtifactType, ...]:
        """The artifact types this group's steps can create.

        The union of `step.produces`, in declaration order, without duplicates.
        A step that may return `None` on a given run still contributes its
        declared type here; `produces=()` steps (side-effect only) contribute
        nothing. Read-only: the source of truth is each step's `produces`.
        """
        result: list[ArtifactType] = []
        for step in self.steps or ():
            for artifact_type in step.produces or ():
                if artifact_type not in result:
                    result.append(artifact_type)
        return tuple(result)

    def agents(self) -> list[Group]:
        """Deprecated alias for `as_units()`; use `as_units()`."""
        return self.as_units()

    def branch_unmatched(
        self, event: Event, context: Context | None
    ) -> tuple[str, Any] | None:
        """No branch gate on a plain agent."""
        return None

    async def run(self, event: Event, context: Context) -> Patch | None:
        """Default: runs `self.steps` via `execute()` (the effects-first
        path — write a `Step` subclass or `@step` function instead of
        overriding this).

        Overriding `run()` to return a `Patch` by hand is a low-level,
        internal escape hatch for cases `effects` genuinely can't express —
        everyday code writes a `Step` subclass or an `@step` function instead.
        No example in this repo overrides it; only this repo's own tests do.
        """
        await self.execute(context, event)
        return None

    @staticmethod
    def _input_cursor(
        step: Step,
        artifacts: list[Artifact[Any]],
        scope_value: Any,
    ) -> dict[type, dict[str, int]]:
        """The step's input view: {type: {artifact id: version}}."""
        cursor: dict[type, dict[str, int]] = {}
        for artifact in artifacts:
            if not _scope_matches(step.scope, scope_value, artifact):
                continue
            cursor.setdefault(type(artifact.data), {})[artifact.id] = artifact.version
        return cursor

    async def execute(self, context: Context, event: Event | None = None) -> None:
        """Runs the agent's produces (usually on an event).

        Effects-first (§24): class steps write `effects.*`, function steps `call.effects.*`
        and return None; the *runtime* compiles the effect slot into one
        atomic patch. This method
        only *runs* the produces — it does not build a patch. (`run` remains the
        group-level escape hatch for custom Group subclasses that assemble a
        change-set by hand; the runtime merges its result after the effects.)
        """
        if not self.steps:
            return None
        await self._execute_with_inputs(context, event, self.collect_inputs(context))

    async def _execute_with_inputs(
        self,
        context: Context,
        event: Event | None,
        inputs: list[Artifact[Any]],
    ) -> None:
        """Run the produces with an explicit input list.

        `Group` overrides the agent-level inputs (`consumes`) while
        still delegating to the original agent's steps.
        """
        if not self.steps:
            return None
        slot = current_effects()
        log = _produce_runs.get()
        for p in self.steps:
            runs, trigger = self._resolve_produce_call(
                p, event, context, agent=self.name
            )
            if not runs:
                continue
            if p.guard is not None:
                decision = await p.guard.pre(context, event, trigger)
                if not decision.allowed:
                    record_decision(
                        "skipped_guard",
                        agent=self.name,
                        step=p.name,
                        reason=decision.reason,
                        event=event,
                        detail={"guard": decision.code, "phase": "pre"},
                    )
                    continue
            step_inputs = p.collect_inputs(context) if p.selects else inputs
            join = p.join_spec(type(trigger.data)) if trigger is not None else None
            if join is None and trigger is not None:
                join = next(
                    (
                        consume
                        for consume in self.consumes
                        if isinstance(consume, CorrelatedConsume)
                        and type(trigger.data) in consume.require
                    ),
                    None,
                )
            if join is not None and trigger is not None:
                group = join.group_for(context, join.key(trigger.data))
                if group:
                    step_inputs = [
                        *group.values(),
                        *(
                            artifact
                            for artifact in step_inputs
                            if type(artifact.data) not in join.require
                        ),
                    ]
            scope_value = _scope_value(p.scope, trigger)
            input_cursor = self._input_cursor(p, step_inputs, scope_value)
            cursor_key = (self.name, p.name, scope_value)
            trigger_cursor = (
                {type(trigger.data): {trigger.id: trigger.version}}
                if trigger is not None
                else {}
            )
            seen_cursor = trigger_cursor
            if seen_cursor and context._step_cursors.get(cursor_key) == seen_cursor:
                continue
            before = len(slot.operations) if slot is not None else 0
            started_at = datetime.now(UTC)
            started = time.monotonic()
            call = StepInvocation(
                context=context,
                inputs=step_inputs,
                event=event,
                trigger=trigger,
                scope=scope_value,
                cursor={t: dict(v) for t, v in input_cursor.items()},
                invocation=current_invocation(),
            )
            if p.guard is not None:
                decision = await p.guard.post(call)
                if not decision.allowed:
                    record_decision(
                        "skipped_guard",
                        agent=self.name,
                        step=p.name,
                        reason=decision.reason,
                        event=event,
                        detail={"guard": decision.code, "phase": "post"},
                    )
                    continue
            produce_token = set_current_produce(p.name)
            context_token = set_step_context(context)
            call_token = set_step_invocation(call)
            try:
                if p.timeout is not None:
                    async with asyncio.timeout(p.timeout):
                        result = await invoke_step(p, call)
                else:
                    result = await invoke_step(p, call)
                p._apply_result(result, call.effects, call)
                if p.provenance and slot is not None:
                    _apply_provenance(p, call, slot, before)
                if seen_cursor:
                    context._step_cursors[cursor_key] = seen_cursor
            finally:
                reset_step_invocation(call_token)
                reset_step_context(context_token)
                reset_current_produce(produce_token)
                # Record the produce even when it raises — a failing produce is
                # exactly what a trace should show (the span is then the error
                # span, with this produce's partial operations/latency).
                if log is not None:
                    operations = (
                        len(slot.operations) if slot is not None else 0
                    ) - before
                    log.append(
                        (
                            p.name,
                            operations,
                            (time.monotonic() - started) * 1000,
                            started_at,
                        )
                    )
        return None

    @staticmethod
    def _resolve_produce_call(
        p: Step,
        event: Event | None,
        context: Context,
        *,
        agent: str = "",
    ) -> tuple[bool, Artifact[Any] | None]:
        """Whether to call `p.run()` for `event`, and the triggering
        artifact to put on the `StepInvocation.trigger` field (see `Step`'s
        docstring, and `StepInvocation`'s, for the full contract).

        Two modes, chosen per step:

        - A step with a `StepReaction` (or an explicit `select=`) has an
          explicit event contract. Only that contract decides whether the
          event matches, and its typed parameters are pure reads. A missing
          required read is reported by input resolution instead of silently
          skipping the step.
        - A step without one keeps the reactive default: its typed inputs
          are both the local event gate and its readiness gate, so a singular
          required input that is not part of the event keeps the step
          waiting. This is what a dispatcher group (`on=[UserMsg, Project]`
          with stages that wait for `Project`) relies on.

        In both modes, a CREATED/UPDATED/STALE event whose artifact was
        deleted earlier in the same generation is skipped: `call.trigger` is
        only ever a live, correctly-typed artifact. A DELETED event is exempt
        (there, `context.get(...)` returning `None` *is* the event).
        """
        reads = p.gate_specs()
        if event is None:
            return (reads is None), None
        explicit = getattr(p, "_explicit_inputs", False)

        def skip(reason: str) -> tuple[bool, Artifact[Any] | None]:
            record_decision(
                "skipped_gate",
                agent=agent,
                step=p.name,
                reason=reason,
                event=event,
            )
            return False, None

        if reads is not None:
            matched = any(
                trigger.matches(event, context)
                for consume in reads
                for trigger in consume.to_triggers()
            )
            required = [
                consume
                for consume in reads
                if getattr(consume, "required", True)
                and consume.artifact_type
                not in set(getattr(context.resources, "registered_types", ()))
            ]
            if not matched and (explicit or required):
                return skip("event_mismatch")
            if not explicit and event.type is not EventType.ARTIFACT_DELETED:
                for consume in required:
                    if not consume.collect(context):
                        return skip("missing_input")
        trigger = context.get(event.artifact_id)
        if (
            reads is not None
            and trigger is None
            and event.type is not EventType.ARTIFACT_DELETED
        ):
            return skip("stale_event")
        return True, trigger

    @property
    def wake_source(self) -> str:
        """Where the wake contract comes from: explicit, reaction, steps, none."""
        if self._explicit_wake:
            return "explicit"
        if self._reaction_consumes() is not None:
            return "reaction"
        if self.steps:
            return "steps"
        return "none"

    @property
    def on(self) -> tuple[Consume, ...]:
        """The group's wake contract (canonical name; `consumes` is an alias)."""
        return tuple(self.consumes)

    def __repr__(self) -> str:
        return f"Group({self.name!r}, on={self.consumes!r})"


def normalize_groups(
    *,
    steps: Sequence[Any] | None = None,
    groups: Sequence[Any] | None = None,
    agents: Sequence[Any] | None = None,
) -> list[Group]:
    """Normalize `steps`/`groups` into scheduling units.

    A raw step becomes a group of one. `groups=` accepts a `Group` or an
    object exposing `.as_units()` (or the legacy `.agents()`) and expands it
    eagerly, in order. `agents=` is the deprecated alias for `groups=`.
    """
    if groups is not None and agents is not None:
        raise TypeError("normalize_groups takes groups= or agents=, not both")
    units = groups if groups is not None else agents
    result: list[Group] = []

    def add_unit(unit: Any, *, allow_step: bool) -> None:
        if isinstance(unit, Group):
            result.append(unit)
            return
        if isinstance(unit, Step):
            if not allow_step:
                raise TypeError(
                    "groups= accepts a Group or a source, not Step; "
                    "pass raw steps to steps=[...] instead"
                )
            result.append(Group(unit))
            return
        source = getattr(unit, "as_units", None) or getattr(unit, "agents", None)
        if not callable(source):
            raise TypeError(
                "groups= expects a Group or an object with .as_units()/.agents(), "
                f"got {type(unit).__name__}"
            )
        expanded = source()
        if not isinstance(expanded, Sequence):
            raise TypeError(
                f"{type(unit).__name__}.as_units() must return a sequence of "
                f"groups, got {type(expanded).__name__}"
            )
        for item in expanded:
            add_unit(item, allow_step=False)

    for step in steps or ():
        if isinstance(step, Group):
            raise TypeError("steps= accepts Step, not Group; pass groups=[...] instead")
        add_unit(step, allow_step=True)
    for unit in units or ():
        add_unit(unit, allow_step=False)
    return result


Agent = Group
normalize_agents = normalize_groups

__all__ = [
    "Agent",
    "Group",
    "normalize_agents",
    "normalize_groups",
]
