"""Tool-use loop engines for LLM agents: \"LLM decides → tool → … → answer\".

Two loop variants:
- `ToolUse` — a blocking loop in a single produce (simple, atomic);
- `ToolUseHITL` — reactive, step by step: can ask the human clarifying
  questions (`type:\"ask\"` → `PendingQuestion`) and resume after the answer
  (§60). Intermediate steps are state (`Observation`).

Both end in a `ToolAnswer` artifact (the LLM final answer, §68); your produces
turn it into domain artifacts. `ToolAnswer.agent` distinguishes answers from
different LLM agents in one Runtime.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from ...artifacts import Artifact, ArtifactKey
from ...context import Context
from ..base import Tool
from ..contracts import model_output_text, truncate_text
from ..runlog import execute_tool

QueryIdOf = Callable[[Artifact[Any]], str]
GoalOf = Callable[[Context, Artifact[Any] | None, str], str]
ToolOutputRedactor = Callable[[Context, str, dict[str, Any], str], str]
ToolEventHandler = Callable[[str, dict[str, Any]], Any]
AnswerIdOf = Callable[[Artifact[Any] | None, str], str | None]


class ToolAnswer(BaseModel):
    """Final LLM answer as an artifact (§68). `agent` — which ToolUse created it."""

    agent: str = ""
    query_id: str = ""
    text: str = ""


class Observation(BaseModel):
    """A step in the reactive loop: a tool result (tool) or a human answer (user)."""

    query_id: str
    text: str
    step: int = 0
    source: str = "tool"
    agent: str = ""


class _ToolUseStep(BaseModel):
    """LLM decision inside the blocking loop: call a tool or answer."""

    type: Literal["tool_call", "answer"]
    tool: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    text: str = ""


class _ToolUseStepHITL(BaseModel):
    """LLM decision inside the reactive loop: tool / clarify / answer."""

    type: Literal["tool_call", "answer", "ask"]
    tool: str = ""
    args: dict[str, Any] = Field(default_factory=dict)
    text: str = ""


class _FinalAnswer(BaseModel):
    """Forced answer when the loop hit the step limit."""

    text: str = ""


class _ToolUseAgentBase:
    """Shared plumbing for `ToolUse`/`ToolUseHITL`: tool registry + `_run_tool`.

    Both loops offer the same tool set the same way and execute a tool call
    identically (unknown tool / destructive / exception → a text result the
    LLM sees, never an exception out of the produce). Everything that differs
    between the two — the decision schema, the prompt rules, how history is
    represented, whether a clarifying question can be asked — stays on the
    subclass; this base only holds what is genuinely identical.

    Shared hooks: `query_id_of(artifact)` selects the canonical turn id
    (`artifact.id` by default); `goal_of(context, trigger, query_id)` builds the
    prompt goal; `tool_output_redactor(context, tool_id, args, text)` replaces
    the default `context.resources.redactor`.
    """

    def __init__(
        self,
        system: str,
        tools: Sequence[Tool] | dict[str, Tool],
        *,
        name: str = "llm",
        temperature: float | None = None,
        max_tokens: int | None = None,
        query_id_of: QueryIdOf | None = None,
        goal_of: GoalOf | None = None,
        tool_output_redactor: ToolOutputRedactor | None = None,
        answer_id: str | ArtifactKey[ToolAnswer] | None = None,
        answer_id_of: AnswerIdOf | None = None,
        on_event: ToolEventHandler | None = None,
        on_typed_event: Callable[[Any], Any] | None = None,
    ):
        if answer_id is not None and answer_id_of is not None:
            raise TypeError("pass answer_id= or answer_id_of=, not both")
        if (
            isinstance(answer_id, ArtifactKey)
            and answer_id.artifact_type is not ToolAnswer
        ):
            raise TypeError("ToolUse answer_id must be an ArtifactKey[ToolAnswer]")
        self.answer_id = answer_id
        self.answer_id_of = answer_id_of
        self.on_event = on_event
        self.on_typed_event = on_typed_event
        self.name = name
        self.system = system
        self.tools = (
            {t.name: t for t in tools} if not isinstance(tools, dict) else dict(tools)
        )
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.query_id_of: QueryIdOf = query_id_of or (lambda artifact: artifact.id)
        self.goal_of: GoalOf = goal_of or self._default_goal
        self.tool_output_redactor: ToolOutputRedactor | None = tool_output_redactor

    @staticmethod
    def _default_goal(
        context: Context, trigger: Artifact[Any] | None, query_id: str
    ) -> str:
        artifact = trigger if trigger is not None else context.get(query_id)
        if artifact is None:
            return ""
        return getattr(artifact.data, "text", "") or ""

    async def _emit_event(self, name: str, payload: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        result = self.on_event(name, payload)
        if inspect.isawaitable(result):
            await result

    def _answer_id(self, trigger: Artifact[Any] | None, query_id: str) -> str | None:
        if self.answer_id_of is not None:
            return self.answer_id_of(trigger, query_id)
        if isinstance(self.answer_id, ArtifactKey):
            return self.answer_id(query_id)
        return self.answer_id

    def _write_answer(
        self,
        effects: Any,
        trigger: Artifact[Any] | None,
        query_id: str,
        text: str,
    ) -> None:
        data = ToolAnswer(agent=self.name, query_id=query_id, text=text)
        answer_id = self._answer_id(trigger, query_id)
        if answer_id is not None:
            effects.create_once(data, id=answer_id)
        else:
            effects.create(data)

    def _redact_tool_output(
        self,
        context: Context,
        tool_id: str,
        args: dict[str, Any],
        text: str,
    ) -> str:
        if self.tool_output_redactor is not None:
            return self.tool_output_redactor(context, tool_id, args, text)
        redactor = context.resources.redactor
        return redactor.redact(text) if redactor is not None else text

    def _observation_limit(self, tool: Tool | None) -> int | None:
        limit = (
            getattr(tool, "max_observation_chars", None) if tool is not None else None
        )
        if limit is None:
            limit = getattr(self, "max_observation_chars", None)
        return limit

    def _model_tool_result(
        self,
        context: Context,
        tool: Tool | None,
        tool_id: str,
        args: dict[str, Any],
        text: str,
    ) -> str:
        redacted = self._redact_tool_output(context, tool_id, args, text)
        return truncate_text(redacted, self._observation_limit(tool))

    async def _run_tool(
        self,
        tools: dict[str, Tool],
        tool_id: str,
        args: dict[str, Any],
        *,
        context: Context,
        allow_destructive: bool = False,
        on_invoked: Callable[[str], None] | None = None,
    ) -> str:
        tool = tools.get(tool_id)
        if tool is None:
            available = ", ".join(
                name
                for name, candidate in tools.items()
                if getattr(candidate, "visible_to_llm", True)
            )
            return self._model_tool_result(
                context,
                None,
                tool_id,
                args,
                f"Unknown tool '{tool_id}'. Available: {available}",
            )
        if not getattr(tool, "visible_to_llm", True):
            return self._model_tool_result(
                context,
                tool,
                tool_id,
                args,
                f"Tool '{tool_id}' is internal and not available to the LLM.",
            )
        # Authz: a principal may be denied executing a tool. Denial raises (it is
        # not an agent bug to swallow), propagating like a guardrail violation.
        context.resources.require_authorized("execute", tool_id)
        if tool.destructive and not allow_destructive:
            return self._model_tool_result(
                context,
                tool,
                tool_id,
                args,
                f"Tool '{tool_id}' is destructive and not offered to the LLM.",
            )
        try:
            output = await execute_tool(tool, args, resources=context.resources)
        except Exception as exc:  # noqa: BLE001 — tool failure is returned to the LLM
            return self._model_tool_result(
                context, tool, tool_id, args, f"Tool '{tool_id}' failed: {exc}"
            )
        result_tool: Tool | None = tool
        result_id = tool_id
        invoked = getattr(output, "invoked_tool", "") or ""
        if invoked:
            result_id = invoked
            if on_invoked is not None:
                on_invoked(invoked)
            catalog = getattr(tool, "_catalog", None)
            peek = getattr(catalog, "peek", None)
            if callable(peek):
                candidate = peek(invoked)
                if isinstance(candidate, Tool):
                    result_tool = candidate
        if not output.ok:
            info = output.error_info
            error = output.error or (str(info) if info is not None else "tool failed")
            if info is None:
                return self._model_tool_result(
                    context, result_tool, result_id, args, error
                )
            code = f" [{info.code}]" if info.code else ""
            retryable = " (retryable)" if info.retryable else ""
            return self._model_tool_result(
                context,
                result_tool,
                result_id,
                args,
                f"Tool '{result_id}' failed{code}{retryable}: {error}",
            )
        return self._model_tool_result(
            context,
            result_tool,
            result_id,
            args,
            model_output_text(output, result_tool),
        )
