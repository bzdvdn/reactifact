"""Ready-made LLM tool-loop groups."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal, TypedDict, Unpack, cast

from .._step import Step
from ..artifacts import ArtifactKey
from ..consume import Consume
from ..flow.groups import NodeGroup
from ..flow.nodes import BaseNode
from ..interrupt import PendingQuestion
from ..tools import Tool
from ..tools.use import (
    DeferredToolGroup,
    Observation,
    ToolAnswer,
    ToolUse,
    ToolUseHITL,
)
from ..tools.use.base import (
    AnswerIdOf,
    GoalOf,
    QueryIdOf,
    ToolEventHandler,
    ToolOutputRedactor,
)


class ToolUseOptions(TypedDict, total=False):
    """Keyword options accepted by `ToolUseGroup`/`HITLToolGroup`.

    `ToolUseGroup` forwards these to `_ToolUseGroupBase`; spelling them here
    lets mypy and IDEs see every option instead of an opaque `**kwargs`.
    `HITLToolGroup` rejects the blocking-only ones (`mode`,
    `max_observation_chars`, `native_answer_ok`, `on_event`) at construction.
    """

    name: str | None
    follow_steps: Sequence[Any] | None
    tool_on: Sequence[Any] | None
    finish_on: Sequence[Any] | None
    tool_step: Any | None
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
    #: Blocking loop only.
    mode: Literal["json", "native", "auto"]
    max_observation_chars: int | None
    native_answer_ok: Callable[[str], bool] | None
    #: Shared by both loops.
    query_id_of: QueryIdOf | None
    goal_of: GoalOf | None
    tool_output_redactor: ToolOutputRedactor | None
    answer_id: str | ArtifactKey[ToolAnswer] | None
    answer_id_of: AnswerIdOf | None
    on_event: ToolEventHandler | None


_BLOCKING_ONLY = frozenset(
    {"mode", "max_observation_chars", "native_answer_ok", "on_event"}
)


class _ToolUseGroupBase(NodeGroup):
    """Shared constructor for `ToolUseGroup` and `HITLToolGroup`."""

    system: str = ""
    tools: Sequence[Tool] | dict[str, Tool] = ()
    max_steps: int = 8
    temperature: float | None = None
    max_tokens: int | None = None
    #: Blocking-loop options; `HITLToolGroup` rejects the unsupported ones.
    mode: Literal["json", "native", "auto"] = "json"
    max_observation_chars: int | None = None
    native_answer_ok: Callable[[str], bool] | None = None
    #: Shared tool-loop hooks.
    query_id_of: QueryIdOf | None = None
    goal_of: GoalOf | None = None
    tool_output_redactor: ToolOutputRedactor | None = None
    answer_id: str | ArtifactKey[ToolAnswer] | None = None
    answer_id_of: AnswerIdOf | None = None
    on_event: ToolEventHandler | None = None
    #: Extra wake contracts for the tool phase (on top of the mount trigger).
    tool_on: Sequence[Any] = ()
    #: Extra wake contracts for the finish phase (on top of `ToolAnswer`).
    finish_on: Sequence[Any] = ()

    def _extra_consumes(self, llm_name: str) -> tuple[Consume, ...]:
        return ()

    def _make_tool_step(self, llm_name: str) -> BaseNode:
        return ToolUse(
            name=llm_name,
            system=self.system,
            tools=self.tools,
            max_steps=self.max_steps,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            deferred_tool_groups=getattr(self, "deferred_tool_groups", ()),
            mode=self.mode,
            max_observation_chars=self.max_observation_chars,
            query_id_of=self.query_id_of,
            goal_of=self.goal_of,
            tool_output_redactor=self.tool_output_redactor,
            native_answer_ok=self.native_answer_ok,
            answer_id=self.answer_id,
            answer_id_of=self.answer_id_of,
            on_event=self.on_event,
        )

    def __init__(
        self,
        *,
        name: str | None = None,
        steps: Sequence[Any] | None = None,
        follow_steps: Sequence[Any] | None = None,
        tool_on: Sequence[Any] | None = None,
        finish_on: Sequence[Any] | None = None,
        tool_step: Any | None = None,
        tool_name: str | None = None,
        system: str | None = None,
        tools: Sequence[Tool] | dict[str, Tool] | None = None,
        max_steps: int | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        mode: Literal["json", "native", "auto"] | None = None,
        max_observation_chars: int | None = None,
        query_id_of: QueryIdOf | None = None,
        goal_of: GoalOf | None = None,
        tool_output_redactor: ToolOutputRedactor | None = None,
        native_answer_ok: Callable[[str], bool] | None = None,
        answer_id: str | ArtifactKey[ToolAnswer] | None = None,
        answer_id_of: AnswerIdOf | None = None,
        on_event: ToolEventHandler | None = None,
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
        if tool_step is not None and not isinstance(tool_step, (BaseNode, Step)):
            raise TypeError("tool_step= must be a ToolUse/ToolUseHITL BaseNode")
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
        if mode is not None:
            self.mode = mode
        if max_observation_chars is not None:
            self.max_observation_chars = max_observation_chars
        if query_id_of is not None:
            self.query_id_of = query_id_of
        if goal_of is not None:
            self.goal_of = goal_of
        if tool_output_redactor is not None:
            self.tool_output_redactor = tool_output_redactor
        if native_answer_ok is not None:
            self.native_answer_ok = native_answer_ok
        if answer_id is not None:
            self.answer_id = answer_id
        if answer_id_of is not None:
            self.answer_id_of = answer_id_of
        if on_event is not None:
            self.on_event = on_event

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

    def pipeline_groups(
        self, *, name: str, consumes: Any | None = None
    ) -> list[NodeGroup]:
        """Split the tool loop and the user's finish steps into agents."""
        llm_name = (
            getattr(self, "llm_name", None)
            or self.name
            or (self.__class__.__name__.lower())
        )
        display_name = name or llm_name
        domain = list(BaseNode._normalize_consumes(consumes) or ())
        if not domain:
            raise ValueError(
                f"{type(self).__name__} {display_name!r} is mounted without consumes; "
                "pass on= via Pipeline.on(trigger, fragment)"
            )
        tool_agent = NodeGroup(
            f"{display_name}:tool",
            steps=[cast(BaseNode, self.tool_step)],
            priority=self.priority,
            wakes=self.wakes,
            retry=self.retry,
            timeout=self.timeout,
            concurrency_limit=self.concurrency_limit,
            capabilities=self.capabilities,
        )
        tool_consumes = [
            *domain,
            *list(BaseNode._normalize_consumes(self.tool_on) or ()),
            *self._tool_agent_consumes(llm_name),
        ]
        agents = [
            NodeGroup(
                tool_agent,
                on=tool_consumes,
                name=tool_agent.name,
            )
        ]
        if self.follow_steps:
            finish_consumes = [
                Consume.by_field(ToolAnswer, "agent", llm_name),
                *list(BaseNode._normalize_consumes(self.finish_on) or ()),
            ]
            finish_agent = NodeGroup(
                f"{display_name}:finish",
                steps=cast(Sequence[BaseNode], self.follow_steps),
                priority=self.priority,
                wakes=self.wakes,
                retry=self.retry,
                timeout=self.timeout,
                concurrency_limit=self.concurrency_limit,
                capabilities=self.capabilities,
            )
            agents.append(
                NodeGroup(finish_agent, on=finish_consumes, name=finish_agent.name)
            )
        return agents

    def flow_groups(self, *, name: str, consumes: Any | None = None) -> list[NodeGroup]:
        return self.pipeline_groups(name=name, consumes=consumes)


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
        invalid = sorted(_BLOCKING_ONLY.intersection(kwargs))
        if invalid:
            names = ", ".join(f"{name}=" for name in invalid)
            raise TypeError(f"HITLToolGroup does not take {names}")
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

    def _make_tool_step(self, llm_name: str) -> BaseNode:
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
            query_id_of=self.query_id_of,
            goal_of=self.goal_of,
            tool_output_redactor=self.tool_output_redactor,
            answer_id=self.answer_id,
            answer_id_of=self.answer_id_of,
        )


__all__ = [
    "HITLToolGroup",
    "ToolUseGroup",
]
