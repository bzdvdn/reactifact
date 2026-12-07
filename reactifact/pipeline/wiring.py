"""Reactive wiring for a `Pipeline`: groups, branches and stages.

`Pipeline` mixes this in. A group is a `Consume` on artifacts, never a direct
call to another group; `branch` narrows only the entry event, and `stage` groups
groups into quiescence barriers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    Self,
    TypeVar,
    cast,
    overload,
    runtime_checkable,
)

from pydantic import BaseModel

from ..branching.cases import (
    Case,
    case_label,
    case_matches,
    resolve_default,
    validate_cases,
)
from ..consume import Consume
from ..context import Context
from ..events import Event
from ..group import Group
from ..group.reaction import StepReaction
from ..step import Step
from .schedule import WakeMode

_T = TypeVar("_T", bound=BaseModel)

if TYPE_CHECKING:
    from ..contracts.wiring import WiringReport


@runtime_checkable
class PipelineFragment(Protocol):
    """A reusable group (a tool loop, a recipe, a subflow)."""

    def pipeline_groups(
        self, *, name: str, consumes: Any | None = None
    ) -> Sequence[Group]: ...


def _fragment_provider(unit: Any) -> Any:
    """The canonical `pipeline_groups` hook, with `pipeline_agents` compat."""
    return getattr(unit, "pipeline_groups", None) or getattr(
        unit, "pipeline_agents", None
    )


def _step_consumes(agent: Group) -> list[Consume]:
    specs: list[Consume] = []
    for step in agent.steps or ():
        specs.extend(step.gate_specs() or step.wake_specs() or ())
    return specs


def _require_mount_consumes(agent: Group, *, source: str) -> None:
    """Reject a mounted step group with no explicit wake contract."""
    if agent.steps and not agent.consumes:
        raise TypeError(
            f"Pipeline.mount: {source} has no on=...; pass the wake "
            "contract explicitly. Trigger derivation is only for the low-level "
            "Runtime(steps=...)/Group constructor, not for pipeline authoring."
        )


def _normalize_on(on: Any) -> tuple[Consume, ...]:
    """Normalize a `pipeline.*(on=...)` wake contract into `Consume` specs."""
    specs = Step._normalize_on(on)
    if not specs:
        raise TypeError("on= needs at least one artifact type or Consume")
    return specs


def _infer_step_on(step: Step, *, source: str) -> tuple[Consume, ...]:
    """Infer the single wake contract of a raw step.

    Exactly one gated typed input is the trigger; several inputs are ambiguous
    and need an explicit `Pipeline.on(...)`.
    """
    gated = [select for select in step.inputs if select.gate]
    if len(gated) == 1:
        return (gated[0].to_consume(),)
    if not gated:
        raise TypeError(f"{source}: step has no typed input; pass on=...")
    raise TypeError(
        f"{source}: ambiguous trigger ({len(gated)} gated inputs); pass on=..."
    )


def _case_condition(
    key: Callable[[Any], Any],
    case: Case,
    cases: Mapping[Case, Any],
    default: Case | None,
) -> Any:
    def matches(artifact: Any) -> bool:
        value = key(artifact.data)
        if default is not None and case == default:
            known = any(case_matches(value, item) for item in cases)
            return not known or case_matches(value, case)
        return case_matches(value, case)

    return matches


def _group_outputs(agent: Group) -> frozenset[type[Any]]:
    return frozenset(agent.produces)


def _branch_group(unit: Group | Step, on: type[BaseModel]) -> Group:
    """Wrap a branch case Step in a group gated only by the branch event."""
    if isinstance(unit, StepReaction):
        raise TypeError(
            "Pipeline.branch cases take a Step, a Group or a sequence of them; "
            "wrap a StepReaction in Group(steps=[...])"
        )
    if isinstance(unit, Group):
        return unit
    # A raw step is the branch entry handler: the branch event is its only
    # gate, and its typed parameters stay reads. Adding them to `selects`
    # would put every input type into the agent's wake set.
    clone = unit._with_gate((Consume(on, required=False),))
    return Group(steps=[clone], name=clone.name)


@dataclass(frozen=True)
class Branch:
    """One conditional routing group: `on` + key/cases + its groups."""

    name: str
    on: type[BaseModel]
    key: Callable[[Any], Any]
    cases: Mapping[Case, tuple[Group, ...]]
    default: Case | None = None

    @property
    def outputs(self) -> Mapping[Case, frozenset[type[Any]]]:
        """Possible artifact types per case (conditional, not guaranteed)."""
        return {
            case: frozenset().union(*(_group_outputs(b) for b in agents))
            for case, agents in self.cases.items()
        }


class _BranchGroup(Group):
    """A group that gates only the branch's entry event.

    Later events keep the inner agent's original triggers: the branch condition
    narrows `on`, not the whole group.
    """

    def __init__(
        self,
        agent: Group,
        *,
        on: type[BaseModel],
        key: Callable[[Any], Any],
        case: Case,
        cases: Mapping[Case, Any],
        default: Case | None,
        name: str,
        branch: str,
    ) -> None:
        inner = agent
        consumed: Sequence[Consume] = agent.consumes or _step_consumes(inner)
        base = [spec for spec in consumed if spec.artifact_type is not on]
        condition = _case_condition(key, case, cases, default)
        branch_consume = Consume(on, condition=condition)
        super().__init__(
            inner,
            on=[branch_consume, *base],
            name=name,
        )
        # Keep the branch trigger and every downstream trigger untouched; only
        # `on` goes through the case gate (see matching_triggers).
        triggers: list[Any] = []
        seen: set[tuple[Any, Any]] = set()
        for trigger in (*branch_consume.to_triggers(), *agent.triggers):
            trigger_key = (trigger.artifact_type, trigger.event_type)
            if trigger_key in seen:
                continue
            seen.add(trigger_key)
            triggers.append(trigger)
        self.triggers = triggers
        self._branch_name = branch
        self._branch_on = on
        self._branch_key = key
        self._branch_case = case
        self._branch_cases = dict(cases)
        self._branch_default = default

    def _branch_allows(self, event: Event, context: Context | None) -> bool:
        if event.artifact_type is not self._branch_on:
            return True
        if context is None:
            return False
        artifact = context.get(event.artifact_id)
        if artifact is None:
            return False
        value = self._branch_key(artifact.data)
        if (
            self._branch_default is not None
            and self._branch_case == self._branch_default
        ):
            known = any(case_matches(value, item) for item in self._branch_cases)
            return not known or case_matches(value, self._branch_case)
        return case_matches(value, self._branch_case)

    def branch_unmatched(
        self, event: Event, context: Context | None
    ) -> tuple[str, Any] | None:
        """The branch/value when `key` returned an unknown case and no default."""
        if event.artifact_type is not self._branch_on or context is None:
            return None
        artifact = context.get(event.artifact_id)
        if artifact is None:
            return None
        value = self._branch_key(artifact.data)
        known = any(case_matches(value, item) for item in self._branch_cases)
        if self._branch_default is None and not known:
            return self._branch_name, value
        return None

    def matching_triggers(
        self, event: Event, context: Context | None = None
    ) -> list[Any]:
        if not self._branch_allows(event, context):
            return []
        return super().matching_triggers(event, context)


def _case_name(
    names: Mapping[Case, str] | None,
    case: Case,
    suffix: str,
) -> str | None:
    if not names:
        return None
    label = case_label(case)
    candidates: list[Any] = [f"{label}{suffix}", label, f"{case}{suffix}", case]
    if isinstance(case, Enum):
        candidates.extend([f"{case.name}{suffix}", case.name])
    for candidate in candidates:
        value = names.get(candidate)
        if value:
            return value
    return None


@dataclass(slots=True)
class _StageSpec:
    name: str
    reopen: bool = False
    wake: WakeMode = "turn"
    groups: list[Group] = field(default_factory=list)


class _StageScope:
    """Context manager for one `Pipeline.stage`; also supports direct calls."""

    def __init__(self, pipeline: WiringMixin, spec: _StageSpec) -> None:
        self.pipeline = pipeline
        self.spec = spec

    def __enter__(self) -> _StageScope:
        if self.pipeline._current_stage is not None:
            raise ValueError("Pipeline.stage cannot be nested")
        self.pipeline._current_stage = self.spec
        return self

    def __exit__(self, *exc: Any) -> None:
        self.pipeline._current_stage = None

    @overload
    def on(
        self, trigger: Any, unit: PipelineFragment, **kwargs: Any
    ) -> list[Group]: ...

    @overload
    def on(self, trigger: Any, unit: Group | Step, **kwargs: Any) -> Group: ...

    def on(self, *args: Any, **kwargs: Any) -> Group | list[Group]:
        return cast(
            Group | list[Group],
            self.pipeline._with_stage(self.spec, self.pipeline.on, *args, **kwargs),
        )

    def mount(self, *args: Any, **kwargs: Any) -> list[Group]:
        return cast(
            list[Group],
            self.pipeline._with_stage(self.spec, self.pipeline.mount, *args, **kwargs),
        )

    def branch(self, *args: Any, **kwargs: Any) -> list[Group]:
        return cast(
            list[Group],
            self.pipeline._with_stage(self.spec, self.pipeline.branch, *args, **kwargs),
        )


class WiringMixin:
    """Mutable authoring surface shared by `Pipeline` and its stage scopes."""

    name: str
    _groups: list[Group]
    _stages: list[_StageSpec]
    _branches: list[Branch]
    _current_stage: _StageSpec | None
    _frozen: bool
    _wiring_cache: WiringReport | None

    def __getattr__(self, name: str) -> Any:
        if name in {"agent", "group", "step"}:
            raise AttributeError(
                f"Pipeline.{name} was removed; use Pipeline.on(trigger, step) "
                "or an explicit Group(steps=[...])"
            )
        raise AttributeError(f"{type(self).__name__} has no attribute {name!r}")

    @property
    def groups(self) -> list[Group]:
        """The wiring units, in order (canonical name)."""
        if self._stages:
            return [group for stage in self._stages for group in stage.groups]
        return list(self._groups)

    @property
    def agents(self) -> list[Group]:
        """Deprecated alias for `groups`."""
        return self.groups

    def _all_groups(self) -> list[Group]:
        return self.groups

    def _check_mutable(self) -> None:
        if self._frozen:
            raise RuntimeError(
                f"Pipeline {self.name!r} is frozen and cannot be changed; "
                "build a new Pipeline to change the wiring"
            )

    def _add(self, group: Group) -> Group:
        self._check_mutable()
        if hasattr(self, "_wiring_cache"):
            self._wiring_cache = None
        existing = self._all_groups()
        if any(item.name == group.name for item in existing):
            raise ValueError(
                f"Pipeline {self.name!r}: group name {group.name!r} is used "
                "more than once; pass name= to distinguish groups"
            )
        if self._current_stage is not None:
            self._current_stage.groups.append(group)
        elif self._stages:
            raise ValueError(
                f"Pipeline {self.name!r} uses stages; add the group inside "
                "pipeline.stage(...) instead of a flat pipeline.group"
            )
        else:
            self._groups.append(group)
        return group

    def _with_stage(
        self, spec: _StageSpec, method: Any, *args: Any, **kwargs: Any
    ) -> Any:
        previous = self._current_stage
        self._current_stage = spec
        try:
            return method(*args, **kwargs)
        finally:
            self._current_stage = previous

    def stage(
        self,
        name: str,
        *,
        reopen: bool = False,
        wake: WakeMode = "turn",
    ) -> _StageScope:
        """Start a named stage; use it as a context manager.

        All groups must then be added inside stages. A stage is an execution
        barrier: it settles before the next one starts.
        """
        self._check_mutable()
        if not name:
            raise ValueError("Pipeline.stage name must be a non-empty string")
        if wake not in ("turn", "context", "events"):
            raise ValueError(
                "Pipeline.stage wake must be 'turn', 'context' or 'events'"
            )
        if any(stage.name == name for stage in self._stages):
            raise ValueError(
                f"Pipeline {self.name!r}: stage {name!r} is used more than once"
            )
        if self._groups:
            raise ValueError(
                f"Pipeline {self.name!r} already has flat groups; use stages "
                "from the start or use a flat pipeline without stages"
            )
        spec = _StageSpec(name=name, reopen=reopen, wake=wake)
        self._stages.append(spec)
        return _StageScope(self, spec)

    @overload
    def on(
        self,
        trigger: Any,
        unit: PipelineFragment,
        *,
        name: str | None = None,
        prefix: str = "",
        retry: Any = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> list[Group]: ...

    @overload
    def on(
        self,
        trigger: Any,
        unit: Group | Step,
        *,
        name: str | None = None,
        prefix: str = "",
        retry: Any = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Group: ...

    def on(
        self,
        trigger: Any,
        unit: Any,
        *,
        name: str | None = None,
        prefix: str = "",
        retry: Any = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Group | list[Group]:
        """Wire one trigger to one step, one group or one fragment.

        `trigger` accepts an artifact type, a `Select[T]` filter, a `Consume`
        (advanced) or a sequence of them. Exactly one unit follows: a `Step`,
        a prebuilt `Group` or a pipeline fragment. Several steps need an
        explicit `Group(steps=[...])`. This is point wiring for a step/group;
        use `mount(...)` for a prebuilt group that already declares `on=`, a
        fragment or a sequence. Raw steps stay pure.
        """
        specs = _normalize_on(trigger)

        provider = _fragment_provider(unit)
        if callable(provider):
            fragment = unit
            unit_name = (
                name or getattr(fragment, "name", None) or type(fragment).__name__
            )
            if prefix:
                unit_name = f"{prefix}:{unit_name}"
            resolved = provider(name=unit_name, consumes=specs)
            if not isinstance(resolved, Sequence):
                raise TypeError("pipeline_groups() must return a sequence of Group")
            return [self._add(cast(Group, item)) for item in resolved]

        if isinstance(unit, Group):
            group_name = name or unit.name
            if prefix:
                group_name = f"{prefix}:{group_name}" if group_name else prefix
            created = Group(
                unit,
                on=specs,
                name=group_name,
                retry=retry,
                timeout=timeout,
                fallback=fallback,
                fallback_on=fallback_on,
                fallback_skip=fallback_skip,
                priority=priority,
                concurrency_limit=concurrency_limit,
                capabilities=capabilities,
            )
            return self._add(created)

        if not isinstance(unit, Step):
            raise TypeError(
                "Pipeline.on expects one Step, one Group or one fragment; "
                f"got {type(unit).__name__}. Wrap several steps in "
                "Group(steps=[...], on=...)"
            )

        group = Group(
            steps=[unit],
            on=specs,
            name=(f"{prefix}:{name}" if prefix and name else name) or unit.name,
            retry=retry,
            timeout=timeout,
            fallback=fallback,
            fallback_on=fallback_on,
            fallback_skip=fallback_skip,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )
        return self._add(group)

    def mount(
        self,
        unit: Group | Step | PipelineFragment | Sequence[Any],
        *,
        name: str | None = None,
        prefix: str = "",
    ) -> list[Group]:
        """Mount already-wired groups, a sub-pipeline, or raw single-input steps.

        `Pipeline.on(trigger, unit)` is the canonical way to attach a wake
        contract. `mount` is for groups that already have one (or for a
        single-input step whose trigger is unambiguous); fragments need an
        explicit `on(trigger, fragment)`.
        """
        if isinstance(unit, (list, tuple)):
            sequence_mounted: list[Group] = []
            for item in cast("Sequence[Any]", unit):
                sequence_mounted.extend(self.mount(item, name=name, prefix=prefix))
            return sequence_mounted

        auto_wired = False
        provider = _fragment_provider(unit)
        if callable(provider):
            unit_name = name or getattr(unit, "name", None) or type(unit).__name__
            resolved = provider(name=unit_name, consumes=None)
            if not isinstance(resolved, Sequence):
                raise TypeError("pipeline_groups() must return a sequence of Group")
            produced = list(resolved)
        elif isinstance(unit, Step):
            gated = [select for select in unit.inputs if select.gate]
            inferred = (
                _infer_step_on(unit, source="Pipeline.mount")
                if len(gated) == 1
                else None
            )
            auto_wired = True
            produced = [Group(steps=[unit], on=inferred, name=name or unit.name)]
        elif isinstance(unit, Group):
            produced = [Group(unit, name=name) if name is not None else unit]
        else:
            sub_groups = getattr(unit, "groups", None)
            if sub_groups is not None and not callable(sub_groups):
                produced = []
                for item in sub_groups:
                    produced.extend(self.mount(item, name=name, prefix=prefix))
                return produced
            source = getattr(unit, "as_units", None) or getattr(unit, "agents", None)
            if not callable(source):
                raise TypeError(
                    "Pipeline.mount expects Group, Step, a sub-pipeline, a "
                    "sequence, or an object with .as_units()"
                )
            expanded = source()
            if not isinstance(expanded, Sequence):
                raise TypeError(
                    f"{type(unit).__name__}.as_units() must return a sequence "
                    f"of groups, got {type(expanded).__name__}"
                )
            produced = [cast(Group, item) for item in expanded]

        mounted: list[Group] = []
        for agent in produced:
            if not auto_wired:
                _require_mount_consumes(
                    agent,
                    source=f"group {getattr(agent, 'name', type(agent).__name__)!r}",
                )
            if prefix:
                renamed = Group(
                    agent,
                    on=agent.consumes or None,
                    name=f"{prefix}:{agent.name}",
                    triggers=agent.triggers if not agent.consumes else None,
                )
                mounted.append(self._add(renamed))
            else:
                mounted.append(self._add(agent))
        return mounted

    def add(
        self,
        unit: Group | Step | PipelineFragment | Sequence[Any],
        *,
        name: str | None = None,
        prefix: str = "",
    ) -> Self:
        """Legacy alias for `mount`, returning `self` for fluent authoring."""
        self.mount(unit, name=name, prefix=prefix)
        return self

    def branch(
        self,
        *,
        on: type[_T],
        key: Callable[[_T], Case],
        cases: Mapping[Case, Group | Step | Sequence[Group | Step]],
        default: Case | None = None,
        names: Mapping[Case, str] | None = None,
    ) -> list[Group]:
        """Bind one or more agents to an artifact field value.

        `key` receives the artifact's data; each case may contain a `Group`,
        a raw `Step` or a sequence of them. A `Step` is wrapped in a group that
        reacts to `on`; the inner group's other triggers keep working unchanged. `default` names the case
        that also covers values not present in `cases`. Case keys may be
        strings or members of one `Enum`; labels in contracts/UI use `.value`,
        and `key` may return the member or its `.value`.
        """
        if not cases:
            raise ValueError("Pipeline.branch needs at least one case")
        validate_cases(cases)
        default = resolve_default(default, cases)

        branch_name = self.name
        if any(item.name == branch_name for item in self._branches):
            branch_name = f"{self.name}:{len(self._branches) + 1}"

        bound: list[Group] = []
        by_case: dict[Case, list[Group]] = {}
        for case, members in cases.items():
            if isinstance(members, (Group, Step)):
                units = [members]
            elif isinstance(members, Sequence):
                units = list(members)
            else:
                raise TypeError(
                    f"Pipeline.branch case {case!r} expects a Group, a Step "
                    "or a sequence of them"
                )
            if not units:
                raise ValueError(f"Pipeline.branch case {case!r} has no units")
            agents = [_branch_group(unit, on) for unit in units]
            label = case_label(case)
            for index, agent in enumerate(agents):
                suffix = f":{index}" if len(agents) > 1 else ""
                default_name = label if len(agents) == 1 else f"{label}:{index}"
                agent_name = _case_name(names, case, suffix) or default_name
                agent = _BranchGroup(
                    agent,
                    on=on,
                    key=key,
                    case=case,
                    cases=cases,
                    default=default,
                    name=agent_name,
                    branch=branch_name,
                )
                bound.append(self._add(agent))
                by_case.setdefault(case, []).append(agent)
        self._branches.append(
            Branch(
                name=branch_name,
                on=on,
                key=key,
                cases={case: tuple(items) for case, items in by_case.items()},
                default=default,
            )
        )
        return bound


__all__ = ["Branch", "PipelineFragment", "WiringMixin"]
