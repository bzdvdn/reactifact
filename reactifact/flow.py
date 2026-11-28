"""`Flow`: typed wiring for reactive agents.

A `Flow` declares the seed/answer artifacts and binds each `Agent` to the
artifacts that wake it. It compiles to a `Pipeline`, so the runtime, chat,
daemon and web adapters stay unchanged. Wiring stays declarative: a binding is
a `Consume` on artifacts, never a direct call to another agent.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from .agent import Agent, AgentBinding, Step
from .consume import Consume
from .context import Context
from .events import Event
from .pipeline import Pipeline


@runtime_checkable
class FlowFragment(Protocol):
    """A reusable group of bindings (a tool loop, a recipe, a subflow)."""

    def flow_bindings(
        self, *, name: str, consumes: Any | None = None
    ) -> Sequence[AgentBinding]: ...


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


class _BranchBinding(AgentBinding):
    """A binding that gates only the branch's entry event.

    Later events keep the inner agent's original triggers, exactly like the
    old `Route` recipe: the branch condition narrows `on`, not the whole agent.
    """

    def __init__(
        self,
        agent: Agent,
        *,
        on: type[BaseModel],
        key: Any,
        case: str,
        cases: Mapping[str, Any],
        default: str | None,
        name: str,
        branch: str,
    ) -> None:
        inner = agent.agent if isinstance(agent, AgentBinding) else agent
        base = (
            list(agent.consumes)
            if isinstance(agent, AgentBinding)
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


class Flow:
    """A typed, reactive wiring plan for `Agent`s."""

    def __init__(
        self,
        *,
        seed_type: type[BaseModel] | None = None,
        answer_type: type[BaseModel] | None = None,
        name: str = "flow",
    ) -> None:
        self.seed_type = seed_type
        self.answer_type = answer_type
        self.name = name
        self._bindings: list[AgentBinding] = []

    @property
    def bindings(self) -> list[AgentBinding]:
        return list(self._bindings)

    @property
    def agents(self) -> list[AgentBinding]:
        return list(self._bindings)

    def _add(self, binding: AgentBinding) -> AgentBinding:
        if any(existing.name == binding.name for existing in self._bindings):
            raise ValueError(
                f"Flow {self.name!r}: agent name {binding.name!r} is used more "
                "than once; pass name= to distinguish bindings"
            )
        self._bindings.append(binding)
        return binding

    def bind(
        self,
        unit: Agent | Step,
        *,
        consumes: Any,
        name: str | None = None,
    ) -> AgentBinding:
        """Bind one `Agent` or `Step` to the artifacts in `consumes`."""
        agent = (
            Agent(name=name or unit.name, steps=[unit])
            if isinstance(unit, Step)
            else unit
        )
        return self._add(AgentBinding(agent, consumes=consumes, name=name))

    def mount(
        self,
        unit: Agent | Step | FlowFragment,
        *,
        consumes: Any | None = None,
        name: str | None = None,
        prefix: str = "",
    ) -> list[AgentBinding]:
        """Mount an agent, step, or fragment and return its bindings."""
        provider = getattr(unit, "flow_bindings", None)
        if callable(provider):
            unit_name = name or getattr(unit, "name", None) or type(unit).__name__
            produced = list(provider(name=unit_name, consumes=consumes))
        elif isinstance(unit, Step):
            agent = Agent(name=name or unit.name, steps=[unit])
            produced = [AgentBinding(agent, consumes=consumes, name=name)]
        elif isinstance(unit, Agent):
            produced = [AgentBinding(unit, consumes=consumes, name=name)]
        else:
            raise TypeError(
                "Flow.mount expects Agent, Step or an object with flow_bindings()"
            )
        mounted: list[AgentBinding] = []
        for binding in produced:
            if prefix:
                renamed = AgentBinding(
                    binding.agent,
                    consumes=binding.consumes,
                    name=f"{prefix}:{binding.name}",
                )
                mounted.append(self._add(renamed))
            else:
                mounted.append(self._add(binding))
        return mounted

    def branch(
        self,
        *,
        on: type[BaseModel],
        key: Any,
        cases: Mapping[str, Agent | Sequence[Agent]],
        default: str | None = None,
        names: Mapping[str, str] | None = None,
    ) -> list[AgentBinding]:
        """Bind one or more agents to an artifact field value.

        `key` receives the artifact's data; each case becomes a conditional
        wake on `on`, so this is still a reaction, not a jump. The inner
        agent's other triggers keep working unchanged. `default` names the case
        that also covers values not present in `cases`.
        """
        if not cases:
            raise ValueError("Flow.branch needs at least one case")
        if default is not None and default not in cases:
            raise ValueError("Flow.branch default must name one of cases")

        bound: list[AgentBinding] = []
        for case, members in cases.items():
            agents = [members] if isinstance(members, Agent) else list(members)
            if not agents:
                raise ValueError(f"Flow.branch case {case!r} has no agents")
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

    def compile(self) -> Pipeline:
        """Compile the bindings into a `Pipeline` definition."""
        if not self._bindings:
            raise ValueError(f"Flow {self.name!r} has no bindings")
        return Pipeline(
            agents=self._bindings,
            seed_type=self.seed_type,
            answer_type=self.answer_type,
            name=self.name,
        )


__all__ = ["Flow", "FlowFragment"]
