"""Reactive wiring for a `Pipeline`: agents, branches and stages.

`Pipeline` mixes this in. An agent is a `Consume` on artifacts, never a direct
call to another agent; `branch` narrows only the entry event, and `stage` groups
agents into quiescence barriers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, Self, cast, runtime_checkable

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
from ..group import Agent
from ..step import Step
from .schedule import WakeMode


@runtime_checkable
class PipelineFragment(Protocol):
    """A reusable group of agents (a tool loop, a recipe, a subflow)."""

    def pipeline_agents(
        self, *, name: str, consumes: Any | None = None
    ) -> Sequence[Agent]: ...


def _step_consumes(agent: Agent) -> list[Consume]:
    specs: list[Consume] = []
    for step in agent.steps or ():
        specs.extend(step.wake_specs() or ())
    return specs


def _require_mount_consumes(agent: Agent, *, source: str) -> None:
    """Reject a mounted step group with no explicit wake contract."""
    if agent.steps and not agent.consumes:
        raise TypeError(
            f"Pipeline.mount: {source} has no consumes=...; pass the wake "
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

    An explicit `Step.on` wins. Otherwise exactly one gated typed input is the
    trigger; several inputs are ambiguous and need an explicit `on=...`.
    """
    if step.on:
        return tuple(step.on)
    gated = [select for select in step.inputs if select.gate]
    if len(gated) == 1:
        return (gated[0].to_consume(),)
    if not gated:
        raise TypeError(f"{source}: step has no typed input; pass on=...")
    raise TypeError(
        f"{source}: ambiguous trigger ({len(gated)} gated inputs); pass on=..."
    )


def _infer_group_on(steps: Sequence[Step], *, source: str) -> tuple[Consume, ...]:
    if len(steps) == 1:
        return _infer_step_on(steps[0], source=source)
    raise TypeError(f"{source}: several steps need an explicit on=...")


def _case_condition(
    key: Any,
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


def _agent_outputs(agent: Agent) -> frozenset[type[Any]]:
    outputs: set[type[Any]] = set()
    for step in agent.steps or ():
        if step.produces == ():
            continue
        if step.artifact_type is not None:
            outputs.add(step.artifact_type)
        outputs.update(step.produces or ())
    return frozenset(outputs)


@dataclass(frozen=True)
class Branch:
    """One conditional routing group: `on` + key/cases + its agents."""

    name: str
    on: type[BaseModel]
    key: Any
    cases: Mapping[Case, tuple[Agent, ...]]
    default: Case | None = None

    @property
    def outputs(self) -> Mapping[Case, frozenset[type[Any]]]:
        """Possible artifact types per case (conditional, not guaranteed)."""
        return {
            case: frozenset().union(*(_agent_outputs(b) for b in agents))
            for case, agents in self.cases.items()
        }


class _BranchAgent(Agent):
    """An agent that gates only the branch's entry event.

    Later events keep the inner agent's original triggers: the branch condition
    narrows `on`, not the whole agent.
    """

    def __init__(
        self,
        agent: Agent,
        *,
        on: type[BaseModel],
        key: Any,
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
            consumes=[branch_consume, *base],
            name=name,
        )
        # Keep the branch trigger and every downstream trigger untouched; only
        # `on` goes through the case gate (see matching_triggers).
        triggers: Sequence[Any] = agent.triggers
        self.triggers = [*branch_consume.to_triggers(), *triggers]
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
    agents: list[Agent] = field(default_factory=list)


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

    def step(self, *args: Any, **kwargs: Any) -> Agent:
        return cast(
            Agent,
            self.pipeline._with_stage(self.spec, self.pipeline.step, *args, **kwargs),
        )

    def group(self, *args: Any, **kwargs: Any) -> Agent:
        return cast(
            Agent,
            self.pipeline._with_stage(self.spec, self.pipeline.group, *args, **kwargs),
        )

    def agent(self, *args: Any, **kwargs: Any) -> Agent:
        return self.group(*args, **kwargs)

    def mount(self, *args: Any, **kwargs: Any) -> list[Agent]:
        return cast(
            list[Agent],
            self.pipeline._with_stage(self.spec, self.pipeline.mount, *args, **kwargs),
        )

    def branch(self, *args: Any, **kwargs: Any) -> list[Agent]:
        return cast(
            list[Agent],
            self.pipeline._with_stage(self.spec, self.pipeline.branch, *args, **kwargs),
        )


class WiringMixin:
    """Mutable authoring surface shared by `Pipeline` and its stage scopes."""

    name: str
    _agents: list[Agent]
    _stages: list[_StageSpec]
    _branches: list[Branch]
    _current_stage: _StageSpec | None
    _frozen: bool

    @property
    def agents(self) -> list[Agent]:
        """The wiring units, in order."""
        if self._stages:
            return [agent for stage in self._stages for agent in stage.agents]
        return list(self._agents)

    @property
    def groups(self) -> list[Agent]:
        """Canonical alias for `agents`."""
        return self.agents

    def _all_agents(self) -> list[Agent]:
        return self.agents

    def _check_mutable(self) -> None:
        if self._frozen:
            raise RuntimeError(
                f"Pipeline {self.name!r} is frozen and cannot be changed; "
                "build a new Pipeline to change the wiring"
            )

    def _add(self, agent: Agent) -> Agent:
        self._check_mutable()
        existing = self._all_agents()
        if any(item.name == agent.name for item in existing):
            raise ValueError(
                f"Pipeline {self.name!r}: agent name {agent.name!r} is used "
                "more than once; pass name= to distinguish agents"
            )
        if self._current_stage is not None:
            self._current_stage.agents.append(agent)
        elif self._stages:
            raise ValueError(
                f"Pipeline {self.name!r} uses stages; add the agent inside "
                "pipeline.stage(...) instead of a flat pipeline.group"
            )
        else:
            self._agents.append(agent)
        return agent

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

        All agents must then be added inside stages. A stage is an execution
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
        if self._agents:
            raise ValueError(
                f"Pipeline {self.name!r} already has flat agents; use stages "
                "from the start or use a flat pipeline without stages"
            )
        spec = _StageSpec(name=name, reopen=reopen, wake=wake)
        self._stages.append(spec)
        return _StageScope(self, spec)

    def group(
        self,
        unit: Agent | Step | None = None,
        *,
        steps: Sequence[Step] | None = None,
        consumes: Any | None = None,
        on: Any | None = None,
        name: str | None = None,
        retry: Any = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Agent:
        """Create a `Group` and add it to the pipeline.

        Pass one `Step` (or `steps=[...]`) plus `on=...` (an artifact type,
        `Select[T]` or `Consume`). A prebuilt `Group` can be passed without
        `on=`; it is added as-is. `consumes=` remains a compatibility alias.
        """
        if (unit is None) == (steps is None):
            raise TypeError("Pipeline.group takes exactly one of unit= or steps=")
        if consumes is not None and on is not None:
            raise TypeError("Pipeline.group takes consumes= or on=, not both")
        if unit is not None and isinstance(unit, Agent):
            if steps is not None:
                raise TypeError("Pipeline.group takes one unit or steps=, not both")
            created = Agent(
                unit,
                consumes=consumes,
                on=on,
                name=name,
                retry=retry,
                timeout=timeout,
                fallback=fallback,
                fallback_on=fallback_on,
                fallback_skip=fallback_skip,
                priority=priority,
                concurrency_limit=concurrency_limit,
                capabilities=capabilities,
            )
            _require_mount_consumes(created, source=f"agent {created.name!r}")
            return self._add(created)
        if steps is not None:
            steps_list = list(steps)
        elif isinstance(unit, Step):
            steps_list = [unit]
        else:
            raise TypeError("Pipeline.group expects a Step, a Group or steps=[...]")
        if not steps_list:
            raise ValueError("Pipeline.group needs at least one step")
        if consumes is None and on is None:
            on = _infer_group_on(steps_list, source="Pipeline.group")
        agent = Agent(
            steps=steps_list,
            consumes=consumes,
            on=on,
            name=name or steps_list[0].name,
            retry=retry,
            timeout=timeout,
            fallback=fallback,
            fallback_on=fallback_on,
            fallback_skip=fallback_skip,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )
        return self._add(agent)

    def step(
        self,
        unit: Step,
        *,
        on: Any | None = None,
        name: str | None = None,
        retry: Any = None,
        timeout: float | None = None,
        fallback: Step | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Agent:
        """Add one `Step` with its wake contract.

        `on=` accepts an artifact type, a `Select[T]` filter or a `Consume`.
        Without `on=`, exactly one gated typed input is used as the trigger;
        several inputs are ambiguous and raise `TypeError`.
        """
        return self.group(
            unit,
            on=on,
            name=name,
            retry=retry,
            timeout=timeout,
            fallback=fallback,
            fallback_on=fallback_on,
            fallback_skip=fallback_skip,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )

    def agent(self, *args: Any, **kwargs: Any) -> Agent:
        """Deprecated alias for `group`."""
        return self.group(*args, **kwargs)

    def mount(
        self,
        unit: Agent | Step | PipelineFragment | Sequence[Any],
        *,
        consumes: Any | None = None,
        on: Any | None = None,
        name: str | None = None,
        prefix: str = "",
    ) -> list[Agent]:
        """Mount an agent, step, group, source, sequence or fragment."""
        if consumes is not None and on is not None:
            raise TypeError("Pipeline.mount takes consumes= or on=, not both")
        if isinstance(unit, (list, tuple)):
            sequence_mounted: list[Agent] = []
            for item in cast("Sequence[Any]", unit):
                sequence_mounted.extend(
                    self.mount(
                        item,
                        consumes=consumes,
                        on=on,
                        name=name,
                        prefix=prefix,
                    )
                )
            return sequence_mounted

        auto_wired = False
        provider = getattr(unit, "pipeline_agents", None)
        if callable(provider):
            unit_name = name or getattr(unit, "name", None) or type(unit).__name__
            wake = (
                consumes
                if consumes is not None
                else _normalize_on(on)
                if on is not None
                else None
            )
            resolved = provider(name=unit_name, consumes=wake)
            if not isinstance(resolved, Sequence):
                raise TypeError("pipeline_agents() must return a sequence of Agent")
            produced = list(resolved)
        elif isinstance(unit, Agent):
            produced = [
                Agent(unit, consumes=consumes, on=on, name=name)
                if consumes is not None or on is not None or name is not None
                else unit
            ]
        elif isinstance(unit, Step):
            produced = [
                Agent(steps=[unit], consumes=consumes, on=on, name=name or unit.name)
            ]
            auto_wired = True
        else:
            source = getattr(unit, "as_units", None) or getattr(unit, "agents", None)
            if not callable(source):
                raise TypeError(
                    "Pipeline.mount expects Agent, Step, a sequence, "
                    "or an object with .as_units()/.agents()/pipeline_agents()"
                )
            expanded = source()
            if not isinstance(expanded, Sequence):
                raise TypeError(
                    f"{type(unit).__name__}.as_units() must return a sequence "
                    f"of agents, got {type(expanded).__name__}"
                )
            produced = [
                Agent(item, consumes=consumes, on=on, name=name) for item in expanded
            ]

        mounted: list[Agent] = []
        for agent in produced:
            if not auto_wired:
                _require_mount_consumes(
                    agent,
                    source=f"agent {getattr(agent, 'name', type(agent).__name__)!r}",
                )
            if prefix:
                renamed = Agent(
                    agent,
                    consumes=agent.consumes or None,
                    name=f"{prefix}:{agent.name}",
                    triggers=agent.triggers if not agent.consumes else None,
                )
                mounted.append(self._add(renamed))
            else:
                mounted.append(self._add(agent))
        return mounted

    def add(
        self,
        unit: Agent | Step | PipelineFragment | Sequence[Any],
        *,
        consumes: Any | None = None,
        on: Any | None = None,
        name: str | None = None,
        prefix: str = "",
    ) -> Self:
        """Mount units and return `self`, for fluent authoring."""
        self.mount(unit, consumes=consumes, on=on, name=name, prefix=prefix)
        return self

    def branch(
        self,
        *,
        on: type[BaseModel],
        key: Any,
        cases: Mapping[Case, Agent | Sequence[Agent]],
        default: Case | None = None,
        names: Mapping[Case, str] | None = None,
    ) -> list[Agent]:
        """Bind one or more agents to an artifact field value.

        `key` receives the artifact's data; each case becomes a conditional
        wake on `on`, so this is still a reaction, not a jump. The inner
        agent's other triggers keep working unchanged. `default` names the case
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

        bound: list[Agent] = []
        by_case: dict[Case, list[Agent]] = {}
        for case, members in cases.items():
            if isinstance(members, (Agent, Agent)):
                agents = [members]
            elif isinstance(members, Sequence):
                agents = list(members)
            else:
                raise TypeError(
                    f"Pipeline.branch case {case!r} expects a Agent, Agent "
                    "or a sequence of them"
                )
            if not agents:
                raise ValueError(f"Pipeline.branch case {case!r} has no agents")
            label = case_label(case)
            for index, agent in enumerate(agents):
                suffix = f":{index}" if len(agents) > 1 else ""
                default_name = label if len(agents) == 1 else f"{label}:{index}"
                agent_name = _case_name(names, case, suffix) or default_name
                agent = _BranchAgent(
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
