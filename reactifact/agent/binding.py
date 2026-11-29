"""`Binding`: an agent plus its reactive wake contract.

A `Binding` is the scheduling unit a `Pipeline`/`Runtime` dispatches. It is
deliberately **not** an `Agent`: the agent carries work and policy, the binding
carries `consumes`, derived triggers and the optional branch condition. Runtime
code sees bindings; contracts and introspection see pure agents.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..context import Context
from ..events import Event
from ..patches import Patch
from ..triggers import Trigger
from .agent import Agent, _bound_inputs
from .step.core import Step


class Binding:
    """An `Agent` bound to the artifacts that wake it."""

    agent: Agent
    consumes: list[Any]
    triggers: list[Trigger]

    def __init__(
        self,
        agent: Agent,
        *,
        consumes: Any | None = None,
        name: str | None = None,
        triggers: Sequence[Trigger] | None = None,
    ) -> None:
        self.agent = agent
        self.name = name or agent.name
        if consumes is None:
            self.consumes = []
            self.triggers = list(triggers if triggers is not None else agent.triggers)
        else:
            specs = [*(Step._normalize_consumes(consumes) or ())]
            if not specs:
                raise ValueError("Binding requires at least one Consume")
            self.consumes = list(specs)
            self.triggers = [
                trigger
                for consume in self.consumes
                for trigger in consume.to_triggers()
            ]

    @classmethod
    def from_agent(cls, agent: Agent, *, name: str | None = None) -> Binding:
        """A default binding for a raw agent: wake from its own triggers."""
        return cls(agent, name=name, triggers=list(agent.triggers))

    @property
    def steps(self) -> Sequence[Step[Any]] | None:
        return self.agent.steps

    @property
    def priority(self) -> int:
        return self.agent.priority

    @property
    def retry(self) -> Any:
        return self.agent.retry

    @property
    def timeout(self) -> float | None:
        return self.agent.timeout

    @property
    def wakes(self) -> Any:
        return self.agent.wakes

    @property
    def concurrency_limit(self) -> int | None:
        return self.agent.concurrency_limit

    @property
    def capabilities(self) -> tuple[str, ...]:
        return self.agent.capabilities

    @property
    def fallback_step(self) -> Step[Any] | None:
        return self.agent.fallback_step

    @property
    def fallback_on(self) -> tuple[type[BaseException], ...]:
        return self.agent.fallback_on

    @property
    def fallback_skip(self) -> tuple[type[BaseException], ...]:
        return self.agent.fallback_skip

    def branch_unmatched(
        self, event: Event, context: Context | None
    ) -> tuple[str, Any] | None:
        """Whether this binding's branch has no case for the value."""
        return None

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
        return [trigger for trigger in self.triggers if trigger.matches(event, context)]

    def collect_inputs(self, context: Context) -> list[Any]:
        if not self.consumes:
            return self.agent.collect_inputs(context)
        inputs: list[Any] = []
        for consume in self.consumes:
            inputs.extend(consume.collect(context))
        builder = context.resources.context_builder
        if builder is not None:
            inputs = builder.build(context, self, inputs)
        return inputs

    async def run(self, event: Event, context: Context) -> Patch | None:
        if type(self.agent).run is Agent.run:
            await self.execute(context, event)
            return None
        current = _bound_inputs.get() or {}
        token = _bound_inputs.set(
            {**current, id(self.agent): self.collect_inputs(context)}
        )
        try:
            return await self.agent.run(event, context)
        finally:
            _bound_inputs.reset(token)

    async def execute(self, context: Context, event: Event | None = None) -> None:
        await self.agent._execute_with_inputs(
            context, event, self.collect_inputs(context)
        )

    def should_fallback(self, error: BaseException) -> bool:
        return self.agent.should_fallback(error)

    async def run_fallback(self, context: Context, event: Event | None) -> None:
        await self.agent.run_fallback(context, event)

    def agents(self) -> list[Agent]:
        return [self.agent]

    def __getattr__(self, name: str) -> Any:
        # Domain attributes/methods stay on the original agent.
        try:
            agent = object.__getattribute__(self, "agent")
        except AttributeError:
            raise AttributeError(name) from None
        return getattr(agent, name)

    def __repr__(self) -> str:
        return f"Binding({self.agent!r}, consumes={self.consumes!r})"


def normalize_bindings(
    *,
    steps: Sequence[Any] | None = None,
    agents: Sequence[Any] | None = None,
    bindings: Sequence[Any] | None = None,
) -> list[Binding]:
    """Normalize `steps`/`agents`/`bindings` into scheduling units.

    `steps=` wraps each raw step in an implicit agent of one. `agents=` accepts
    `Agent`, `Binding` or an object with `.agents()`. `bindings=` accepts the
    same; a raw `Agent` becomes a binding that wakes from its own triggers.
    """
    result: list[Binding] = []

    def add_unit(unit: Any, *, allow_step: bool) -> None:
        if isinstance(unit, Binding):
            result.append(unit)
            return
        if isinstance(unit, Agent):
            result.append(Binding.from_agent(unit))
            return
        if isinstance(unit, Step):
            if not allow_step:
                raise TypeError(
                    "agents= accepts Agent or an AgentSource, not Step; "
                    "pass raw steps to steps=[...] instead"
                )
            group = Agent(name=unit.name, steps=[unit], priority=unit.priority)
            group.concurrency_limit = unit.concurrency_limit
            group.retry = unit.retry
            result.append(Binding.from_agent(group))
            return
        source = getattr(unit, "agents", None)
        if not callable(source):
            raise TypeError(
                "agents= expects Agent, Binding or an object with .agents(), "
                f"got {type(unit).__name__}"
            )
        for agent in source():
            add_unit(agent, allow_step=False)

    for step in steps or ():
        if isinstance(step, (Agent, Binding)):
            raise TypeError(
                "steps= accepts Step, not Agent; pass explicit agents to "
                "agents=/bindings= instead"
            )
        add_unit(step, allow_step=True)
    for agent in agents or ():
        add_unit(agent, allow_step=False)
    for binding in bindings or ():
        add_unit(binding, allow_step=True)
    return result


__all__ = ["Binding", "normalize_bindings"]
