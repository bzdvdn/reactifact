"""Ready-made LLM tool-loop groups."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, TypedDict, Unpack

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
from .group import Group


class ToolUseOptions(TypedDict, total=False):
    """Keyword options accepted by `ToolUseGroup`/`HITLToolGroup`.

    `ToolUseGroup` forwards these to `_ToolUseGroupBase`; spelling them here
    lets mypy and IDEs see `follow_steps`, `tool_on`, `finish_on`, `tool_name`
    and the rest instead of an opaque `**kwargs`.
    """

    name: str | None
    follow_steps: Sequence[Step] | None
    tool_on: Sequence[Any] | None
    finish_on: Sequence[Any] | None
    tool_step: Step | None
    tool_name: str | None
    system: str | None
    tools: Sequence[Tool] | dict[str, Tool] | None
    max_steps: int | None
    temperature: float | None
    max_tokens: int | None
    priority: int | None
    concurrency_limit: int | None
    capabilities: Sequence[str] | None
    retry: Any | None
    timeout: float | None
    wakes: Any


class _ToolUseGroupBase(Group):
    """Shared constructor for `ToolUseGroup` and `HITLToolGroup`."""

    system: str = ""
    tools: Sequence[Tool] | dict[str, Tool] = ()
    max_steps: int = 8
    temperature: float | None = None
    max_tokens: int | None = None
    #: Extra wake contracts for the tool phase (on top of the mount trigger).
    tool_on: Sequence[Any] = ()
    #: Extra wake contracts for the finish phase (on top of `ToolAnswer`).
    finish_on: Sequence[Any] = ()

    def _extra_consumes(self, llm_name: str) -> tuple[Consume, ...]:
        return ()

    def _make_tool_step(self, llm_name: str) -> Step:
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
        steps: Sequence[Step] | None = None,
        follow_steps: Sequence[Step] | None = None,
        tool_on: Sequence[Any] | None = None,
        finish_on: Sequence[Any] | None = None,
        tool_step: Step | None = None,
        tool_name: str | None = None,
        system: str | None = None,
        tools: Sequence[Tool] | dict[str, Tool] | None = None,
        max_steps: int | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Build a tool group without subclassing.

        The tool phase and the finish phase become separate agents. `name` is
        the display name; the tool step keeps its own `tool_name` (or the name
        it was created with) for the `ToolAnswer.agent` filter. `follow_steps`
        names the finish steps; `tool_on`/`finish_on` add wake contracts to
        the two phases explicitly.
        """
        if steps is not None or getattr(type(self), "steps", None) is not None:
            raise TypeError(
                "ToolUseGroup takes follow_steps=, not steps=; the tool step "
                "comes from tool_step= or the group settings"
            )
        if tool_step is not None and not isinstance(tool_step, Step):
            raise TypeError("tool_step= must be a ToolUse/ToolUseHITL Step")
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

        step_name = getattr(tool_step, "name", "") if tool_step is not None else ""
        llm_name = (
            step_name
            or tool_name
            or name
            or self.name
            or self.__class__.__name__.lower()
        )
        self.llm_name = llm_name
        self.tool_step = (
            tool_step if tool_step is not None else self._make_tool_step(llm_name)
        )
        chosen_follow = (
            follow_steps
            if follow_steps is not None
            else getattr(type(self), "follow_steps", None)
        )
        self.follow_steps = (
            list(chosen_follow) if chosen_follow is not None else list(self.steps or ())
        )
        # Kept for callers that inspected the old internal attribute.
        self.user_steps = self.follow_steps
        self.tool_on = list(
            tool_on if tool_on is not None else getattr(type(self), "tool_on", ())
        )
        self.finish_on = list(
            finish_on if finish_on is not None else getattr(type(self), "finish_on", ())
        )
        self.steps = [self.tool_step, *self.follow_steps]
        super().__init__(name=name, **kwargs)

    def _tool_agent_consumes(self, llm_name: str) -> list[Consume]:
        return [*self._extra_consumes(llm_name)]

    def pipeline_groups(self, *, name: str, consumes: Any | None = None) -> list[Group]:
        """Split the tool loop and the user's finish steps into agents."""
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
                "pass on= via Pipeline.on(trigger, fragment)"
            )
        tool_agent = Group(
            f"{display_name}:tool",
            steps=[self.tool_step],
            priority=self.priority,
            wakes=self.wakes,
            retry=self.retry,
            timeout=self.timeout,
            concurrency_limit=self.concurrency_limit,
            capabilities=self.capabilities,
        )
        tool_consumes = [
            *domain,
            *list(Step._normalize_consumes(self.tool_on) or ()),
            *self._tool_agent_consumes(llm_name),
        ]
        agents = [
            Group(
                tool_agent,
                on=tool_consumes,
                name=tool_agent.name,
            )
        ]
        if self.follow_steps:
            finish_consumes = [
                Consume.by_field(ToolAnswer, "agent", llm_name),
                *list(Step._normalize_consumes(self.finish_on) or ()),
            ]
            finish_agent = Group(
                f"{display_name}:finish",
                steps=self.follow_steps,
                priority=self.priority,
                wakes=self.wakes,
                retry=self.retry,
                timeout=self.timeout,
                concurrency_limit=self.concurrency_limit,
                capabilities=self.capabilities,
            )
            agents.append(
                Group(finish_agent, on=finish_consumes, name=finish_agent.name)
            )
        return agents

    #: Compatibility alias; `pipeline_groups` is canonical.
    pipeline_agents = pipeline_groups


class ToolUseGroup(_ToolUseGroupBase):
    """Ordinary LLM tool loop: blocking, no HITL."""

    deferred_tool_groups: Sequence[DeferredToolGroup] = ()

    def __init__(
        self,
        *,
        deferred_tool_groups: Sequence[DeferredToolGroup] | None = None,
        **kwargs: Unpack[ToolUseOptions],
    ) -> None:
        if deferred_tool_groups is not None:
            self.deferred_tool_groups = deferred_tool_groups
        super().__init__(**kwargs)


class HITLToolGroup(_ToolUseGroupBase):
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
        **kwargs: Unpack[ToolUseOptions],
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

    def _make_tool_step(self, llm_name: str) -> Step:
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


ToolUseAgent = ToolUseGroup
HITLToolAgent = HITLToolGroup

__all__ = [
    "HITLToolAgent",
    "HITLToolGroup",
    "ToolUseAgent",
    "ToolUseGroup",
]
