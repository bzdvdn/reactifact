"""Ready-made LLM tool-loop groups."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ..consume import Consume
from ..interrupt import PendingQuestion
from ..step import Step
from ..tools import Tool
from ..tools.use import (
    DeferredToolGroup,
    Observation,
    ToolAnswer,
    ToolUse,
    ToolUseHITL,
)
from .binding import Binding


class _ToolLoopBase(Binding):
    """Shared constructor for `ToolLoop` and `HITLToolLoop`."""

    system: str = ""
    tools: Sequence[Tool] | dict[str, Tool] = ()
    max_steps: int = 8
    temperature: float | None = None
    max_tokens: int | None = None

    def _extra_consumes(self, llm_name: str) -> tuple[Consume, ...]:
        return ()

    def _make_tool_step(self, llm_name: str) -> Step[Any]:
        return ToolUse(
            name=llm_name,
            system=self.system,
            tools=self.tools,
            max_steps=self.max_steps,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            deferred_tool_groups=getattr(self, "deferred_tool_groups", ()),
        )

    def __init__(
        self,
        *,
        name: str | None = None,
        steps: Sequence[Step[Any]] | None = None,
        system: str | None = None,
        tools: Sequence[Tool] | dict[str, Tool] | None = None,
        max_steps: int | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Build a tool group without subclassing.

        Wake wiring is added by the binding's `consumes`; the tool phase and
        the finish phase become separate bindings.
        """
        if system is not None:
            self.system = system
        if tools is not None:
            self.tools = tools
        if max_steps is not None:
            self.max_steps = max_steps
        if temperature is not None:
            self.temperature = temperature
        if max_tokens is not None:
            self.max_tokens = max_tokens

        llm_name = name or self.name or self.__class__.__name__.lower()
        self.llm_name = llm_name
        self.tool_step = self._make_tool_step(llm_name)
        self.user_steps = list(steps) if steps is not None else list(self.steps or ())
        self.steps = [self.tool_step, *self.user_steps]
        super().__init__(name=name, **kwargs)

    def _tool_binding_consumes(self, llm_name: str) -> list[Consume]:
        return [*self._extra_consumes(llm_name)]

    def pipeline_bindings(
        self, *, name: str, consumes: Any | None = None
    ) -> list[Binding]:
        """Split the tool loop and the user's finish steps into bindings."""
        llm_name = (
            getattr(self, "llm_name", None)
            or self.name
            or (self.__class__.__name__.lower())
        )
        display_name = name or llm_name
        domain = list(Step._normalize_consumes(consumes) or ())
        if not domain:
            raise ValueError(
                f"{type(self).__name__} {display_name!r} is mounted without consumes; "
                "pass consumes= to Pipeline.mount(...)"
            )
        tool_agent = Binding(
            f"{display_name}:tool",
            steps=[self.tool_step],
            priority=self.priority,
            wakes=self.wakes,
            retry=self.retry,
            timeout=self.timeout,
            concurrency_limit=self.concurrency_limit,
            capabilities=self.capabilities,
        )
        bindings = [
            Binding(
                tool_agent,
                consumes=[*domain, *self._tool_binding_consumes(llm_name)],
                name=tool_agent.name,
            )
        ]
        if self.user_steps:
            finish_agent = Binding(
                f"{display_name}:finish",
                steps=self.user_steps,
                priority=self.priority,
                wakes=self.wakes,
                retry=self.retry,
                timeout=self.timeout,
                concurrency_limit=self.concurrency_limit,
                capabilities=self.capabilities,
            )
            bindings.append(
                Binding(
                    finish_agent,
                    consumes=[Consume.by_field(ToolAnswer, "agent", llm_name)],
                    name=finish_agent.name,
                )
            )
        return bindings


class ToolLoop(_ToolLoopBase):
    """Ordinary LLM tool loop: blocking, no HITL."""

    deferred_tool_groups: Sequence[DeferredToolGroup] = ()

    def __init__(
        self,
        *,
        deferred_tool_groups: Sequence[DeferredToolGroup] | None = None,
        **kwargs: Any,
    ) -> None:
        if deferred_tool_groups is not None:
            self.deferred_tool_groups = deferred_tool_groups
        super().__init__(**kwargs)


class HITLToolLoop(_ToolLoopBase):
    """HITL LLM tool loop: reactive, can ask a human."""

    max_asks: int = 2
    max_approvals: int = 3
    resume_announce: Callable[[str], str] | None = None

    def __init__(
        self,
        *,
        max_asks: int | None = None,
        max_approvals: int | None = None,
        resume_announce: Callable[[str], str] | None = None,
        **kwargs: Any,
    ) -> None:
        if max_asks is not None:
            self.max_asks = max_asks
        if max_approvals is not None:
            self.max_approvals = max_approvals
        if resume_announce is not None:
            self.resume_announce = resume_announce
        super().__init__(**kwargs)

    def _extra_consumes(self, llm_name: str) -> tuple[Consume, ...]:
        return (
            Consume.by_field(Observation, "agent", llm_name),
            Consume(
                PendingQuestion,
                condition=lambda a: a.data.notes.get("agent") == llm_name,
            ),
        )

    def _make_tool_step(self, llm_name: str) -> Step[Any]:
        return ToolUseHITL(
            name=llm_name,
            system=self.system,
            tools=self.tools,
            max_steps=self.max_steps,
            max_asks=self.max_asks,
            max_approvals=self.max_approvals,
            resume_announce=self.resume_announce,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )


__all__ = ["HITLToolLoop", "ToolLoop"]
