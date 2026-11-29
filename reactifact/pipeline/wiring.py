"""Reactive wiring for a `Pipeline`: bindings, branches and stages.

`Pipeline` mixes this in. A binding is a `Consume` on artifacts, never a direct
call to another agent; `branch` narrows only the entry event, and `stage` groups
bindings into quiescence barriers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, Self, cast, runtime_checkable

from pydantic import BaseModel

from ..agent import Agent, Binding, Step
from ..consume import Consume
from ..context import Context
from ..events import Event
from .schedule import WakeMode


@runtime_checkable
class PipelineFragment(Protocol):
    """A reusable group of bindings (a tool loop, a recipe, a subflow)."""

    def pipeline_bindings(
        self, *, name: str, consumes: Any | None = None
    ) -> Sequence[Binding]: ...


@dataclass(frozen=True, slots=True)
class _BranchCase:
    branch: str
    case: str
    default: bool = False


def _step_consumes(agent: Agent) -> list[Consume]:
    specs: list[Consume] = []
    for step in agent.steps or ():
        specs.extend(step.wake_specs() or ())
    return specs


def _case_condition(
    key: Any,
    case: str,
    cases: Mapping[str, Any],
    default: str | None,
) -> Any:
    def matches(artifact: Any) -> bool:
        value = key(artifact.data)
        if default is not None and case == default:
            return bool(value not in cases or value == case)
        return bool(value == case)

    return matches


class _BranchBinding(Binding):
    """A binding that gates only the branch's entry event.

    Later events keep the inner agent's original triggers: the branch condition
    narrows `on`, not the whole agent.
    """

    def __init__(
        self,
        agent: Agent | Binding,
        *,
        on: type[BaseModel],
        key: Any,
        case: str,
        cases: Mapping[str, Any],
        default: str | None,
        name: str,
        branch: str,
    ) -> None:
        inner = agent.agent if isinstance(agent, Binding) else agent
        base = (
            list(agent.consumes)
            if isinstance(agent, Binding)
            else _step_consumes(agent)
        )
        base = [spec for spec in base if spec.artifact_type is not on]
        condition = _case_condition(key, case, cases, default)
        branch_consume = Consume(on, condition=condition)
        super().__init__(
            inner,
            consumes=[branch_consume, *base],
            name=name,
        )
        # Keep the branch trigger and every downstream trigger untouched; only
        # `on` goes through the case gate (see matching_triggers).
        self.triggers = [*branch_consume.to_triggers(), *list(agent.triggers)]
        self.branch_case = _BranchCase(
            branch=branch, case=case, default=case == default
        )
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
            return bool(value not in self._branch_cases or value == self._branch_case)
        return bool(value == self._branch_case)

    def matching_triggers(
        self, event: Event, context: Context | None = None
    ) -> list[Any]:
        if not self._branch_allows(event, context):
            return []
        return super().matching_triggers(event, context)


@dataclass(slots=True)
class _StageSpec:
    name: str
    reopen: bool = False
    wake: WakeMode = "turn"
    bindings: list[Binding] = field(default_factory=list)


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

    def bind(self, *args: Any, **kwargs: Any) -> Binding:
        return cast(
            Binding,
            self.pipeline._with_stage(self.spec, self.pipeline.bind, *args, **kwargs),
        )

    def mount(self, *args: Any, **kwargs: Any) -> list[Binding]:
        return cast(
            list[Binding],
            self.pipeline._with_stage(self.spec, self.pipeline.mount, *args, **kwargs),
        )

    def branch(self, *args: Any, **kwargs: Any) -> list[Binding]:
        return cast(
            list[Binding],
            self.pipeline._with_stage(self.spec, self.pipeline.branch, *args, **kwargs),
        )


class WiringMixin:
    """Mutable authoring surface shared by `Pipeline` and its stage scopes."""

    name: str
    _bindings: list[Binding]
    _stages: list[_StageSpec]
    _current_stage: _StageSpec | None
    _frozen: bool

    @property
    def bindings(self) -> list[Binding]:
        """The wiring units, in order."""
        if self._stages:
            return [binding for stage in self._stages for binding in stage.bindings]
        return list(self._bindings)

    def _all_bindings(self) -> list[Binding]:
        return self.bindings

    def _check_mutable(self) -> None:
        if self._frozen:
            raise RuntimeError(
                f"Pipeline {self.name!r} is compiled and cannot be changed; "
                "build a new Pipeline to change the wiring"
            )

    def _add(self, binding: Binding) -> Binding:
        self._check_mutable()
        existing = self._all_bindings()
        if any(item.name == binding.name for item in existing):
            raise ValueError(
                f"Pipeline {self.name!r}: agent name {binding.name!r} is used "
                "more than once; pass name= to distinguish bindings"
            )
        if self._current_stage is not None:
            self._current_stage.bindings.append(binding)
        elif self._stages:
            raise ValueError(
                f"Pipeline {self.name!r} uses stages; bind inside "
                "pipeline.stage(...) instead of a flat pipeline.bind"
            )
        else:
            self._bindings.append(binding)
        return binding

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

        All bindings must then be added inside stages. A stage is an execution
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
        if self._bindings:
            raise ValueError(
                f"Pipeline {self.name!r} already has flat bindings; use stages "
                "from the start or compile without stages"
            )
        spec = _StageSpec(name=name, reopen=reopen, wake=wake)
        self._stages.append(spec)
        return _StageScope(self, spec)

    def bind(
        self,
        unit: Agent | Step,
        *,
        consumes: Any,
        name: str | None = None,
    ) -> Binding:
        """Bind one `Agent` or `Step` to the artifacts in `consumes`."""
        agent = (
            Agent(name=name or unit.name, steps=[unit])
            if isinstance(unit, Step)
            else unit
        )
        return self._add(Binding(agent, consumes=consumes, name=name))

    def mount(
        self,
        unit: Agent | Step | Binding | PipelineFragment | Sequence[Any],
        *,
        consumes: Any | None = None,
        name: str | None = None,
        prefix: str = "",
    ) -> list[Binding]:
        """Mount an agent, step, binding, source, sequence or fragment."""
        if isinstance(unit, (list, tuple)):
            sequence_mounted: list[Binding] = []
            for item in unit:
                sequence_mounted.extend(
                    self.mount(
                        item,
                        consumes=consumes,
                        name=name,
                        prefix=prefix,
                    )
                )
            return sequence_mounted

        provider = getattr(unit, "pipeline_bindings", None)
        if callable(provider):
            unit_name = name or getattr(unit, "name", None) or type(unit).__name__
            produced = list(provider(name=unit_name, consumes=consumes))
        elif isinstance(unit, Binding):
            produced = [unit]
        elif isinstance(unit, Step):
            agent = Agent(name=name or unit.name, steps=[unit])
            produced = [
                Binding(agent, consumes=consumes, name=name)
                if consumes is not None
                else Binding.from_agent(agent, name=name)
            ]
        elif isinstance(unit, Agent):
            produced = [
                Binding(unit, consumes=consumes, name=name)
                if consumes is not None
                else Binding.from_agent(unit, name=name)
            ]
        else:
            source = getattr(unit, "agents", None)
            if not callable(source):
                raise TypeError(
                    "Pipeline.mount expects Agent, Step, Binding, a sequence, "
                    "or an object with .agents()/pipeline_bindings()"
                )
            produced = [
                Binding(agent, consumes=consumes, name=name)
                if consumes is not None
                else Binding.from_agent(agent, name=name)
                for agent in source()
            ]

        mounted: list[Binding] = []
        for binding in produced:
            if prefix:
                renamed = Binding(
                    binding.agent,
                    consumes=binding.consumes or None,
                    name=f"{prefix}:{binding.name}",
                    triggers=binding.triggers if not binding.consumes else None,
                )
                mounted.append(self._add(renamed))
            else:
                mounted.append(self._add(binding))
        return mounted

    def add(
        self,
        unit: Agent | Step | Binding | PipelineFragment | Sequence[Any],
        *,
        consumes: Any | None = None,
        name: str | None = None,
        prefix: str = "",
    ) -> Self:
        """Mount units and return `self`, for fluent authoring."""
        self.mount(unit, consumes=consumes, name=name, prefix=prefix)
        return self

    def branch(
        self,
        *,
        on: type[BaseModel],
        key: Any,
        cases: Mapping[str, Agent | Binding | Sequence[Agent | Binding]],
        default: str | None = None,
        names: Mapping[str, str] | None = None,
    ) -> list[Binding]:
        """Bind one or more agents to an artifact field value.

        `key` receives the artifact's data; each case becomes a conditional
        wake on `on`, so this is still a reaction, not a jump. The inner
        agent's other triggers keep working unchanged. `default` names the case
        that also covers values not present in `cases`.
        """
        if not cases:
            raise ValueError("Pipeline.branch needs at least one case")
        if default is not None and default not in cases:
            raise ValueError("Pipeline.branch default must name one of cases")

        bound: list[Binding] = []
        for case, members in cases.items():
            agents = (
                [members] if isinstance(members, (Agent, Binding)) else list(members)
            )
            if not agents:
                raise ValueError(f"Pipeline.branch case {case!r} has no agents")
            for index, agent in enumerate(agents):
                suffix = f":{index}" if len(agents) > 1 else ""
                binding_name = (
                    (names or {}).get(f"{case}{suffix}")
                    or (names or {}).get(case)
                    or f"{agent.name}:{case}{suffix}"
                )
                binding = _BranchBinding(
                    agent,
                    on=on,
                    key=key,
                    case=case,
                    cases=cases,
                    default=default,
                    name=binding_name,
                    branch=self.name,
                )
                bound.append(self._add(binding))
        return bound


__all__ = ["PipelineFragment", "WiringMixin"]
