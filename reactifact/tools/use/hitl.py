from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ...artifacts import Artifact, ArtifactKey
from ...context import Context
from ...effects import Effects
from ...events import Event
from ...interrupt import PendingQuestion, QuestionKind, schema_json
from ...streaming import ProgressKind
from ...structured import structured_llm
from ..base import Tool
from .base import (
    AnswerIdOf,
    GoalOf,
    Observation,
    QueryIdOf,
    ToolAnswer,
    ToolOutputRedactor,
    _FinalAnswer,
    _ToolUseAgentBase,
    _ToolUseStepHITL,
)


@dataclass(frozen=True)
class _Resume:
    query_id: str
    kind: Literal["start", "continue", "resume", "resume_approve"]
    extra: str = ""


class ToolUseHITL(_ToolUseAgentBase):
    """Reactive loop: step by step, can ask the human (HITL, §60).

    The LLM may answer (`answer`), call a tool (`tool_call`, result goes into an
    `Observation`), or ask a clarifying question (`ask` → `PendingQuestion`).
    The human answer comes back into the loop as `Observation(source="user")`.

    Destructive tools are offered to the LLM (unlike `ToolUse`, which excludes
    them entirely) but never executed straight away: a `tool_call` targeting a
    destructive tool creates a `PendingQuestion(kind=QuestionKind.APPROVE)` instead, and
    the call only runs once a human resolves it with an affirmative answer
    (`max_approvals` bounds how many times one conversation can ask).
    Pass `approval_schema=` (a Pydantic model or JSON Schema mapping) to attach
    `resolution_schema` to that approval question so a UI can render a typed
    form; a typed answer must include a boolean `approved` field for
    `question.approved()` to approve the call.

    `_history`/the `ask` dedup check filter `context.list_artifacts(Observation
    | PendingQuestion)` by `query_id` in Python — O(count of that type in the
    whole context), not indexed by `query_id`. Bounded per conversation
    (`max_steps`, `max_asks`), so this is only a real cost if *many*
    long-running conversations share one `Context` — the standard
    one-`Context`-per-session pattern (`SessionStore`, every example in this
    repo) keeps each conversation's own artifact count small regardless of
    how many sessions exist. A real fix would need `RelationGraph` indexed by
    `source_id` (it currently isn't either) plus linking each Observation to
    its goal artifact instead of filtering by field — deliberately not done
    here; flag it if you're sharing one long-lived `Context` across many
    concurrent tool-use conversations.
    """

    artifact_type = ToolAnswer
    produces = (ToolAnswer, Observation, PendingQuestion)
    artifact_type = ToolAnswer

    def __init__(
        self,
        system: str,
        tools: Sequence[Tool] | dict[str, Tool],
        *,
        name: str = "llm",
        max_steps: int = 8,
        max_asks: int = 2,
        max_approvals: int = 3,
        approval_schema: Mapping[str, Any] | type | None = None,
        resume_announce: Callable[[str], str] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_observation_chars: int | None = None,
        query_id_of: QueryIdOf | None = None,
        goal_of: GoalOf | None = None,
        tool_output_redactor: ToolOutputRedactor | None = None,
        answer_id: str | ArtifactKey[ToolAnswer] | None = None,
        answer_id_of: AnswerIdOf | None = None,
    ):
        super().__init__(
            system,
            tools,
            name=name,
            temperature=temperature,
            max_tokens=max_tokens,
            query_id_of=query_id_of,
            goal_of=goal_of,
            tool_output_redactor=tool_output_redactor,
            answer_id=answer_id,
            answer_id_of=answer_id_of,
        )
        self.max_steps = max_steps
        self.max_asks = max_asks
        self.max_approvals = max_approvals
        self.approval_schema = schema_json(approval_schema)
        self.max_observation_chars = max_observation_chars
        # App callback: human answer → status message (kind="status").
        self.resume_announce = resume_announce

    async def run(
        self,
        context: Context,
        effects: Effects,
        event: Event | None,
        trigger: Artifact[Any] | None,
    ) -> Any:
        resume = self._resolve(context, event)
        if resume is None:
            return None
        qid = resume.query_id
        history = self._history(context, qid)
        goal = self.goal_of(context, trigger if resume.kind == "start" else None, qid)

        if resume.kind == "resume":
            self._resume_clarification(context, effects, qid, history, resume.extra)
            return None
        if resume.kind == "resume_approve":
            await self._resume_approval(
                context, effects, qid, history, trigger, resume.extra
            )
            return None
        if len(history) >= self.max_steps:
            await self._forced_answer(
                context, qid, goal, history, effects, trigger=trigger
            )
            return None

        decision = await structured_llm(
            context.resources.llm,
            schema=_ToolUseStepHITL,
            system=self._system_prompt(),
            user=self._user_prompt(goal, history),
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        if decision is None:
            self._answer(qid, "Could not reach a decision.", effects, trigger=trigger)
            return None
        if decision.type == "answer":
            self._answer(qid, decision.text, effects, trigger=trigger)
            return None
        if decision.type == "ask":
            self._handle_ask(
                context, effects, qid, history, decision.text, trigger=trigger
            )
            return None
        if not decision.tool:
            self._answer(qid, "Tool not specified.", effects, trigger=trigger)
            return None
        if self._handle_destructive(context, effects, qid, history, decision):
            return None
        await self._handle_tool_call(context, effects, qid, history, decision)

    def _observe(
        self,
        effects: Effects,
        qid: str,
        step: int,
        text: str,
        *,
        source: str = "tool",
    ) -> None:
        effects.create(
            Observation(
                query_id=qid,
                step=step,
                text=text,
                source=source,
                agent=self.name,
            )
        )

    def _pending(
        self,
        context: Context,
        qid: str,
        *,
        kind: str | None = None,
    ) -> list[Artifact[PendingQuestion]]:
        return [
            question
            for question in context.list_artifacts(PendingQuestion)
            if question.data.notes.get("query_id") == qid
            and (kind is None or question.data.kind == kind)
        ]

    def _resume_clarification(
        self,
        context: Context,
        effects: Effects,
        qid: str,
        history: list[Observation],
        answer: str,
    ) -> None:
        if self.resume_announce is not None:
            context.announce(
                self.resume_announce(answer), kind="status", agent=self.name
            )
        self._observe(effects, qid, len(history) + 1, answer, source="user")

    async def _resume_approval(
        self,
        context: Context,
        effects: Effects,
        qid: str,
        history: list[Observation],
        trigger: Artifact[Any] | None,
        answer: str,
    ) -> None:
        question = trigger
        notes = question.data.notes if question is not None else {}
        tool_id = notes.get("tool_id", "")
        args = notes.get("args", {})
        approved = (
            question.data.approved()
            if question is not None
            else answer.strip().lower() in ("yes", "y", "approve", "approved", "true")
        )
        if approved:
            context.announce(
                f"Calling tool '{tool_id}'…",
                kind=ProgressKind.TOOL,
                phase="start",
                tool=tool_id,
            )
            started = time.monotonic()
            try:
                result = await self._run_tool(
                    self._visible_tools(),
                    tool_id,
                    args,
                    context=context,
                    allow_destructive=True,
                )
            except Exception:
                context.announce(
                    f"Tool '{tool_id}' failed",
                    kind=ProgressKind.TOOL,
                    phase="end",
                    tool=tool_id,
                    ok=False,
                    latency_ms=round((time.monotonic() - started) * 1000, 1),
                )
                raise
            context.announce(
                f"Tool '{tool_id}' finished",
                kind=ProgressKind.TOOL,
                phase="end",
                tool=tool_id,
                ok=True,
                latency_ms=round((time.monotonic() - started) * 1000, 1),
            )
        else:
            result = f"Tool '{tool_id}' call was not approved by the user."
        self._observe(effects, qid, len(history) + 1, result)

    def _handle_ask(
        self,
        context: Context,
        effects: Effects,
        qid: str,
        history: list[Observation],
        text: str,
        *,
        trigger: Artifact[Any] | None = None,
    ) -> None:
        if not text:
            self._answer(qid, "Question not specified.", effects, trigger=trigger)
            return
        asked = [
            question
            for question in self._pending(context, qid, kind=QuestionKind.CLARIFY)
            if question.data.question == text
        ]
        step = len(history) + 1
        if asked:
            answers = [q.data.answer_text() for q in asked if q.data.answered]
            if not answers:
                return  # the same question was already asked and awaits an answer
            self._observe(
                effects,
                qid,
                step,
                (
                    f"You already asked '{text}' and the user answered: "
                    f"{answers[-1]}. Use that answer and proceed to a final answer."
                ),
            )
            return
        if len(self._pending(context, qid, kind=QuestionKind.CLARIFY)) >= self.max_asks:
            self._observe(
                effects,
                qid,
                step,
                (
                    "You have already asked enough clarifying questions. "
                    "Proceed with the tool call using the available values; "
                    "if a value is missing, use a reasonable default and "
                    "note it in the final answer."
                ),
            )
            return
        effects.create(
            PendingQuestion(
                question=text,
                kind=QuestionKind.CLARIFY,
                notes={"query_id": qid, "agent": self.name},
            )
        )

    def _handle_destructive(
        self,
        context: Context,
        effects: Effects,
        qid: str,
        history: list[Observation],
        decision: _ToolUseStepHITL,
    ) -> bool:
        target = self._visible_tools().get(decision.tool)
        if target is None or not target.destructive:
            return False
        step = len(history) + 1
        prior = [
            question
            for question in self._pending(context, qid, kind=QuestionKind.APPROVE)
            if question.data.notes.get("tool_id") == decision.tool
            and question.data.notes.get("args") == decision.args
        ]
        if prior:
            pending = [q for q in prior if not q.data.answered]
            if pending:
                return True  # awaiting the human's decision
            last_approved = prior[-1].data.approved()
            text = (
                f"You already asked to run '{decision.tool}' with these args and "
                f"the user {'approved' if last_approved else 'denied'} it. "
            ) + (
                "Use the result already recorded and proceed."
                if last_approved
                else "Do not ask again; proceed without it."
            )
            self._observe(effects, qid, step, text)
            return True
        if (
            len(self._pending(context, qid, kind=QuestionKind.APPROVE))
            >= self.max_approvals
        ):
            self._observe(
                effects,
                qid,
                step,
                (
                    f"Approval limit ({self.max_approvals}) reached; cannot "
                    f"run destructive tool '{decision.tool}'. Proceed without it."
                ),
            )
            return True
        effects.create(
            PendingQuestion(
                question=(
                    f"Approve running destructive tool '{decision.tool}' with args "
                    f"{json.dumps(decision.args, ensure_ascii=False)}? (yes/no)"
                ),
                kind=QuestionKind.APPROVE,
                notes={
                    "query_id": qid,
                    "agent": self.name,
                    "tool_id": decision.tool,
                    "args": decision.args,
                },
                resolution_schema=(
                    dict(self.approval_schema)
                    if self.approval_schema is not None
                    else None
                ),
            )
        )
        return True

    async def _handle_tool_call(
        self,
        context: Context,
        effects: Effects,
        qid: str,
        history: list[Observation],
        decision: _ToolUseStepHITL,
    ) -> None:
        step = len(history) + 1
        budget = context.resources.budget
        max_tool_calls = budget.max_tool_calls if budget is not None else None
        tracker = context.resources.budget_tracker
        if tracker is not None and tracker.exhausted(budget) is not None:
            self._observe(
                effects,
                qid,
                step,
                "Token/cost budget exhausted; answer based on the available data.",
            )
            return
        tool_history = [
            observation for observation in history if observation.source == "tool"
        ]
        if max_tool_calls is not None and len(tool_history) >= max_tool_calls:
            self._observe(
                effects,
                qid,
                step,
                (
                    f"Tool budget ({max_tool_calls}) exhausted; "
                    "answer based on the available data."
                ),
            )
            return
        context.announce(
            f"Calling tool '{decision.tool}'…",
            kind=ProgressKind.TOOL,
            phase="start",
            tool=decision.tool,
        )
        started = time.monotonic()
        try:
            result = await self._run_tool(
                self._visible_tools(),
                decision.tool,
                decision.args,
                context=context,
            )
        except Exception:
            context.announce(
                f"Tool '{decision.tool}' failed",
                kind=ProgressKind.TOOL,
                phase="end",
                tool=decision.tool,
                ok=False,
                latency_ms=round((time.monotonic() - started) * 1000, 1),
            )
            raise
        context.announce(
            f"Tool '{decision.tool}' finished",
            kind=ProgressKind.TOOL,
            phase="end",
            tool=decision.tool,
            ok=True,
            latency_ms=round((time.monotonic() - started) * 1000, 1),
        )
        self._observe(effects, qid, step, result)

    def _answer(
        self,
        qid: str,
        text: str,
        effects: Effects,
        *,
        trigger: Artifact[Any] | None = None,
    ) -> None:
        self._write_answer(effects, trigger, qid, text)

    def _resolve(self, context: Context, event: Event | None) -> _Resume | None:
        """(query_id, kind, extra): start / continue / resume (human answer)."""
        artifact = context.get(event.artifact_id) if event is not None else None
        if artifact is None:
            return None
        data = artifact.data
        if isinstance(data, Observation):
            return _Resume(data.query_id, "continue")
        if isinstance(data, PendingQuestion):
            if not data.answered:
                return None  # waiting for the human answer
            qid = data.notes.get("query_id")
            if not qid:
                return None
            resume_kind: Literal["resume", "resume_approve"] = (
                "resume_approve" if data.kind == "approve" else "resume"
            )
            return _Resume(qid, resume_kind, data.answer_text())
        if isinstance(data, ToolAnswer):
            return None  # final answer is handled by user produces
        return _Resume(self.query_id_of(artifact), "start")

    @staticmethod
    def _history(context: Context, qid: str) -> list[Observation]:
        observations = [
            o for o in context.list_artifacts(Observation) if o.data.query_id == qid
        ]
        observations.sort(key=lambda o: o.data.step)
        return [o.data for o in observations]

    async def _forced_answer(
        self,
        context: Context,
        qid: str,
        goal: str,
        history: list[Observation],
        effects: Effects,
        trigger: Artifact[Any] | None = None,
    ) -> None:
        forced = await structured_llm(
            context.resources.llm,
            schema=_FinalAnswer,
            system="Answer now based on the available data. "
            'Reply with strict JSON: {"text":"..."}',
            user=self._user_prompt(goal, history),
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        text = (
            forced.text
            if forced is not None and forced.text
            else "Step limit reached; answer based on the available data."
        )
        self._answer(qid, text, effects, trigger=trigger)

    def _visible_tools(self) -> dict[str, Tool]:
        return {
            name: tool
            for name, tool in self.tools.items()
            if getattr(tool, "visible_to_llm", True)
        }

    def _system_prompt(self) -> str:
        schemas = "\n".join(
            f"- {t.name}: {t.description}"
            + (
                " (destructive — running it requires human approval; you may "
                "still call it, the user will be asked to confirm first)"
                if t.destructive
                else ""
            )
            + f"\n  args: {json.dumps(t.schema, ensure_ascii=False)}"
            for t in self._visible_tools().values()
        )
        return (
            f"{self.system}\n\n"
            f"Available tools:\n{schemas}\n\n"
            "You work in a loop, one step at a time. Each step reply with strict "
            "JSON matching this schema: "
            '{"type":"tool_call","tool":"<name>","args":{...}} — call a tool, '
            '{"type":"ask","text":"..."} — ask the user a clarifying question, or '
            '{"type":"answer","text":"..."} — final answer.\n'
            "Rules:\n"
            "- If you lack context a tool needs (e.g. namespace, repository, role), "
            "ask the user via type:ask — never guess or invent it.\n"
            "- Ask at most one question per missing value, and NEVER ask for the "
            "same value twice. Once the user answers, use that answer as-is and "
            "continue with the tool call — proceed even if the answer is short or "
            "unusual.\n"
            "- Call at most one tool per step, and never call the same tool twice "
            "in a row.\n"
            "- After a tool result, give the final answer on the next step, unless "
            "the result is clearly insufficient.\n"
            "- Call a tool only when you lack the information; finish within at "
            "most 3 tool calls — prefer answering over extra calls."
        )

    @staticmethod
    def _user_prompt(goal: str, history: list[Observation]) -> str:
        parts = [
            f"user answer: {o.text}" if o.source == "user" else f"tool result: {o.text}"
            for o in history
        ]
        return f"Goal: {goal}\n\nContext so far:\n" + ("\n".join(parts) or "—")
