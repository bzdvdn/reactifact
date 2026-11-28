"""`AgentBinding`: an agent plus its reactive wake contract."""

from __future__ import annotations

from typing import Any

from ..context import Context
from ..events import Event
from .agent import Agent, _bound_inputs
from .step.core import Step


class AgentBinding(Agent):
    """An `Agent` bound to the artifacts that wake it.

    `Agent` is pure work + policy. A binding is the scheduling unit a
    `Pipeline`/`Runtime` sees: it carries `consumes`, derives `triggers`, and
    delegates execution to the original agent (so class state is preserved).
    """

    agent: Agent

    def __init__(
        self,
        agent: Agent,
        *,
        consumes: Any,
        name: str | None = None,
    ) -> None:
        inner = agent.agent if isinstance(agent, AgentBinding) else agent
        specs = [*(Step._normalize_consumes(consumes) or ())]
        if not specs:
            raise ValueError("AgentBinding requires at least one Consume")
        self.agent = inner
        self.consumes = list(specs)
        triggers = [
            trigger for consume in self.consumes for trigger in consume.to_triggers()
        ]
        super().__init__(
            name=name or inner.name,
            triggers=triggers,
            steps=inner.steps,
            priority=inner.priority,
            wakes=inner.wakes,
            retry=inner.retry,
            timeout=inner.timeout,
            fallback=inner.fallback_step,
            fallback_on=inner.fallback_on,
            fallback_skip=inner.fallback_skip,
            concurrency_limit=inner.concurrency_limit,
            capabilities=inner.capabilities,
        )

    async def run(self, event: Event, context: Context) -> Any:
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

    def collect_inputs(self, context: Context) -> list[Any]:
        inputs: list[Any] = []
        for consume in self.consumes:
            inputs.extend(consume.collect(context))
        builder = context.resources.context_builder
        if builder is not None:
            inputs = builder.build(context, self, inputs)
        return inputs

    def agents(self) -> list[Agent]:
        return [self]

    def __getattr__(self, name: str) -> Any:
        # A binding is a scheduling view; domain attributes/methods stay on the
        # original agent so `Runtime(agents=[binding])` behaves like the agent.
        try:
            agent = object.__getattribute__(self, "agent")
        except AttributeError:
            raise AttributeError(name) from None
        return getattr(agent, name)

    def __repr__(self) -> str:
        return f"AgentBinding({self.agent!r}, consumes={self.consumes!r})"


__all__ = ["AgentBinding"]
