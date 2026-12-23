from __future__ import annotations

import inspect
import json
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal

from ...artifacts import Artifact, ArtifactKey
from ...context import Context
from ...effects import Effects
from ...interaction import Progress
from ...streaming import ProgressKind
from ...structured import structured_llm
from ..base import Tool, tool_progress
from ..catalog import (
    DeferredToolGroup,
    ToolCatalog,
    ToolSelectionContext,
    ToolSelectionObservation,
    ToolSelector,
)
from ..loop import ToolLoop, ToolLoopEvent, ToolLoopEventListener
from .base import (
    AnswerIdOf,
    GoalOf,
    QueryIdOf,
    ToolAnswer,
    ToolEventHandler,
    ToolOutputRedactor,
    _FinalAnswer,
    _ToolUseAgentBase,
    _ToolUseStep,
)


def _usable_native_text(text: str) -> bool:
    from ...tools.native import looks_like_tool_markup

    return bool(text.strip()) and not looks_like_tool_markup(text)


class ToolUse(_ToolUseAgentBase):
    """Blocking loop \"LLM decides → tool → … → answer\" in one node run.

    Simple, no HITL: the LLM either calls a tool or answers. Mount it through
    `create_tool_agent(..., finish=...)`; destructive tools are not offered to
    the LLM.
    """

    produces = (ToolAnswer,)
    artifact_type = ToolAnswer

    artifact_type = ToolAnswer
    produces = (ToolAnswer,)

    def __init__(
        self,
        system: str,
        tools: Sequence[Tool] | dict[str, Tool],
        *,
        name: str = "llm",
        max_steps: int = 8,
        temperature: float | None = None,
        max_tokens: int | None = None,
        deferred_tool_groups: Sequence[DeferredToolGroup] = (),
        catalog: ToolCatalog | None = None,
        tool_selector: ToolSelector | None = None,
        mode: Literal["json", "native", "auto"] = "json",
        max_observation_chars: int | None = None,
        query_id_of: QueryIdOf | None = None,
        goal_of: GoalOf | None = None,
        tool_output_redactor: ToolOutputRedactor | None = None,
        native_answer_ok: Callable[[str], bool] | None = None,
        answer_id: str | ArtifactKey[ToolAnswer] | None = None,
        answer_id_of: AnswerIdOf | None = None,
        on_event: ToolEventHandler | None = None,
        on_typed_event: ToolLoopEventListener | None = None,
    ):
        if mode not in ("json", "native", "auto"):
            raise ValueError("ToolUse.mode must be 'json', 'native' or 'auto'")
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
            on_event=on_event,
            on_typed_event=on_typed_event,
        )
        self.max_steps = max_steps
        self.deferred_tool_groups = list(deferred_tool_groups)
        if catalog is not None and self.deferred_tool_groups:
            raise ValueError(
                "ToolUse: pass catalog= or deferred_tool_groups=, not both"
            )
        self.catalog = catalog
        self.tool_selector = tool_selector
        self.mode = mode
        self.max_observation_chars = max_observation_chars
        self.native_answer_ok = native_answer_ok

    async def run(
        self,
        context: Context,
        effects: Effects,
        trigger: Artifact[Any] | None,
    ) -> Any:
        if trigger is None or isinstance(trigger.data, ToolAnswer):
            return None  # final answer is handled by user produces
        query_id = self.query_id_of(trigger)
        goal = self.goal_of(context, trigger, query_id)
        if self.mode == "json":
            text = await self._json_loop(context, goal)
        else:
            text = await self._native_loop(context, goal)
            accepts = self.native_answer_ok or _usable_native_text
            if self.mode == "auto" and not accepts(text):
                text = await self._json_loop(context, goal)
        self._write_answer(effects, trigger, query_id, text)
        return None

    def _native_tool_loop(self, context: Context, goal: str) -> ToolLoop:
        on_event = self.on_event
        on_typed_event = self.on_typed_event
        redactor = self.tool_output_redactor

        class _NativeToolLoop(ToolLoop):
            async def on_event(self, event: ToolLoopEvent) -> None:
                if on_event is not None:
                    result = on_event(event.kind, event.to_payload())
                    if inspect.isawaitable(result):
                        await result
                if on_typed_event is not None:
                    typed_result = on_typed_event(event)
                    if inspect.isawaitable(typed_result):
                        await typed_result

            def redact_output(
                self, context: Context, call: Any, text: str
            ) -> str | None:
                if redactor is None:
                    return None
                return redactor(context, call.name, call.args, text)

        return _NativeToolLoop(
            source=context,
            system=self.system,
            user=goal,
            tools=self.tools,
            deferred_tool_groups=self.deferred_tool_groups,
            catalog=self.catalog,
            tool_selector=self.tool_selector,
            max_rounds=self.max_steps,
            parallel=True,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            max_observation_chars=self.max_observation_chars,
            redact_tool_outputs=True,
        )

    async def _native_loop(self, context: Context, goal: str) -> str:
        """Provider-native tool calls (OpenAI/DSML) via `ToolLoop`."""
        loop = self._native_tool_loop(context, goal)
        result = await loop.run()
        return (result.text or "").strip()

    async def _json_loop(self, context: Context, goal: str) -> str:
        if self.catalog is not None or self.tool_selector is not None:
            return await self._catalog_loop(context, goal)
        return await self._loop(context, goal)

    def _catalog_for_run(self) -> ToolCatalog:
        if self.catalog is not None:
            return self.catalog.fork(extra_tools=self.tools)
        return ToolCatalog(
            tools=self.tools,
            groups=self.deferred_tool_groups,
            search=False,
            invoke=False,
        )

    async def _select_catalog_tools(
        self,
        catalog: ToolCatalog,
        round_no: int,
        goal: str,
        observations: list[ToolSelectionObservation],
    ) -> dict[str, Tool]:
        if self.tool_selector is None:
            return catalog.visible_tools()
        context = ToolSelectionContext(
            round=round_no,
            query=goal,
            observations=tuple(observations),
            available=catalog.active_names(),
            loaded_groups=catalog.loaded_group_ids,
        )
        selected = self.tool_selector(context)
        if inspect.isawaitable(selected):
            selected = await selected
        return catalog.visible_tools(selected)

    async def _catalog_loop(self, context: Context, goal: str) -> str:
        history: list[str] = []
        observations: list[ToolSelectionObservation] = []
        catalog = self._catalog_for_run()
        budget = context.resources.budget
        max_tool_calls = budget.max_tool_calls if budget is not None else None
        deadline = context.resources.budget_deadline
        tracker = context.resources.budget_tracker
        executed = 0
        progress = Progress(context.announce)
        progress("Deciding next action…", kind=ProgressKind.AGENT, agent=self.name)
        for round_index in range(self.max_steps):
            await self._emit_event(
                "round_start",
                {"round": round_index + 1, "message": "Deciding next action…"},
            )
            if deadline is not None and time.monotonic() >= deadline:
                break
            if tracker is not None and tracker.exhausted(budget) is not None:
                break
            available = await self._select_catalog_tools(
                catalog, round_index + 1, goal, observations
            )
            decision = await structured_llm(
                context.resources.llm,
                schema=_ToolUseStep,
                system=self._system_prompt(available, catalog=catalog),
                user=self._user_prompt(goal, history),
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
            if decision is None:
                text = "Could not reach a decision."
                await self._emit_event("final", {"text": text})
                return text
            if decision.type == "answer":
                await self._emit_event("final", {"text": decision.text})
                return decision.text
            if not decision.tool:
                text = "Tool not specified."
                await self._emit_event("final", {"text": text})
                return text
            if max_tool_calls is not None and executed >= max_tool_calls:
                history.append(
                    "Tool budget exhausted; answer based on the available data."
                )
                continue
            tool = available.get(decision.tool)
            progress_text = (
                tool_progress(tool, decision.args, context.resources.redactor)
                if tool is not None
                else None
            )
            message = progress_text or f"Calling tool '{decision.tool}'…"
            progress(
                message,
                kind=ProgressKind.TOOL,
                phase="start",
                tool=decision.tool,
                agent=self.name,
            )
            await self._emit_event(
                "tool_call",
                {
                    "tool": decision.tool,
                    "args": decision.args,
                    "message": message,
                },
            )
            started = time.monotonic()
            shown_name = decision.tool

            def _on_invoked(name: str) -> None:
                nonlocal shown_name
                shown_name = name

            try:
                result = await self._run_tool(
                    available,
                    decision.tool,
                    decision.args,
                    context=context,
                    on_invoked=_on_invoked,
                )
            except Exception:
                progress(
                    f"Tool '{decision.tool}' failed",
                    kind=ProgressKind.TOOL,
                    phase="end",
                    tool=decision.tool,
                    ok=False,
                    latency_ms=round((time.monotonic() - started) * 1000, 1),
                )
                raise
            failed = result.startswith("Tool '") and " failed" in result
            observations.append(
                ToolSelectionObservation(
                    tool=shown_name,
                    result=result,
                    ok=not failed,
                    error=result if failed else "",
                )
            )
            progress(
                f"Tool '{shown_name}' finished",
                kind=ProgressKind.TOOL,
                phase="end",
                tool=shown_name,
                ok=True,
                latency_ms=round((time.monotonic() - started) * 1000, 1),
            )
            await self._emit_event(
                "tool_result",
                {"tool": shown_name, "message": result},
            )
            executed += 1
            history.append(
                f"tool_call: {decision.tool}({json.dumps(decision.args, ensure_ascii=False)})\n"
                f"result: {result}"
            )
        forced = await structured_llm(
            context.resources.llm,
            schema=_FinalAnswer,
            system="Answer now based on the available data. "
            'Reply with strict JSON: {"text":"..."}',
            user=self._user_prompt(goal, history),
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        if forced is not None and forced.text:
            await self._emit_event("final", {"text": forced.text})
            return forced.text
        text = "Step limit reached; answer based on the available data."
        await self._emit_event("final", {"text": text})
        return text

    async def _loop(self, context: Context, goal: str) -> str:
        history: list[str] = []
        # group_id -> {tool name -> Tool}, populated lazily by `load_tools`;
        # local to this call, not `self` — `ToolUse` instances are shared
        # across concurrent produce() runs (§ Step is declared once).
        loaded_groups: dict[str, dict[str, Tool]] = {}
        loaded_pools: dict[str, dict[str, Tool]] = {}
        budget = context.resources.budget
        max_tool_calls = budget.max_tool_calls if budget is not None else None
        # Runtime only enforces Budget.max_seconds *between* agent runs
        # (Runtime._budget_exhausted): this loop makes several LLM/tool
        # round-trips inside one produce(), so without its own check here a
        # slow provider could blow well past the time budget before the
        # runtime ever gets a chance to see it.
        deadline = context.resources.budget_deadline
        tracker = context.resources.budget_tracker
        executed = 0
        progress = Progress(context.announce)
        progress("Deciding next action…", kind=ProgressKind.AGENT, agent=self.name)
        for round_index in range(self.max_steps):
            await self._emit_event(
                "round_start",
                {"round": round_index + 1, "message": "Deciding next action…"},
            )
            if deadline is not None and time.monotonic() >= deadline:
                break  # time budget exhausted — fall through to the forced answer
            if tracker is not None and tracker.exhausted(budget) is not None:
                break  # token/cost budget exhausted — fall through to the answer
            available = self._available_tools(loaded_groups)
            decision = await structured_llm(
                context.resources.llm,
                schema=_ToolUseStep,
                system=self._system_prompt(available, loaded_groups),
                user=self._user_prompt(goal, history),
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
            if decision is None:
                text = "Could not reach a decision."
                await self._emit_event("final", {"text": text})
                return text
            if decision.type == "answer":
                await self._emit_event("final", {"text": decision.text})
                return decision.text
            if not decision.tool:
                text = "Tool not specified."
                await self._emit_event("final", {"text": text})
                return text
            if decision.tool == "load_tools" and self.deferred_tool_groups:
                history.append(
                    await self._load_tool_group(
                        loaded_groups, decision.args, pools=loaded_pools
                    )
                )
                continue
            if max_tool_calls is not None and executed >= max_tool_calls:
                history.append(
                    "Tool budget exhausted; answer based on the available data."
                )
                continue
            tool = available.get(decision.tool)
            progress_text = (
                tool_progress(tool, decision.args, context.resources.redactor)
                if tool is not None
                else None
            )
            message = progress_text or f"Calling tool '{decision.tool}'…"
            progress(
                message,
                kind=ProgressKind.TOOL,
                phase="start",
                tool=decision.tool,
                agent=self.name,
            )
            await self._emit_event(
                "tool_call",
                {
                    "tool": decision.tool,
                    "args": decision.args,
                    "message": message,
                },
            )
            started = time.monotonic()
            try:
                result = await self._run_tool(
                    available, decision.tool, decision.args, context=context
                )
            except Exception:
                progress(
                    f"Tool '{decision.tool}' failed",
                    kind=ProgressKind.TOOL,
                    phase="end",
                    tool=decision.tool,
                    ok=False,
                    latency_ms=round((time.monotonic() - started) * 1000, 1),
                )
                raise
            progress(
                f"Tool '{decision.tool}' finished",
                kind=ProgressKind.TOOL,
                phase="end",
                tool=decision.tool,
                ok=True,
                latency_ms=round((time.monotonic() - started) * 1000, 1),
            )
            await self._emit_event(
                "tool_result",
                {"tool": decision.tool, "message": result},
            )
            executed += 1
            history.append(
                f"tool_call: {decision.tool}({json.dumps(decision.args, ensure_ascii=False)})\n"
                f"result: {result}"
            )
        # Loop hit the step limit or the time budget: force the LLM to answer
        # based on the data gathered so far.
        forced = await structured_llm(
            context.resources.llm,
            schema=_FinalAnswer,
            system="Answer now based on the available data. "
            'Reply with strict JSON: {"text":"..."}',
            user=self._user_prompt(goal, history),
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        if forced is not None and forced.text:
            await self._emit_event("final", {"text": forced.text})
            return forced.text
        text = "Step limit reached; answer based on the available data."
        await self._emit_event("final", {"text": text})
        return text

    def _available_tools(
        self, loaded_groups: dict[str, dict[str, Tool]]
    ) -> dict[str, Tool]:
        merged = {
            name: tool
            for name, tool in self.tools.items()
            if getattr(tool, "visible_to_llm", True)
        }
        for group_tools in loaded_groups.values():
            for name, tool in group_tools.items():
                if getattr(tool, "visible_to_llm", True):
                    merged[name] = tool
        return merged

    async def _load_tool_group(
        self,
        loaded_groups: dict[str, dict[str, Tool]],
        args: dict[str, Any],
        *,
        pools: dict[str, dict[str, Tool]] | None = None,
    ) -> str:
        group_id = args.get("group_id", "")
        group = next(
            (g for g in self.deferred_tool_groups if g.group_id == group_id), None
        )
        if group is None:
            available = ", ".join(g.group_id for g in self.deferred_tool_groups)
            return (
                f"tool_call: load_tools(group_id={group_id!r})\n"
                f"result: Unknown tool group. Available: {available}"
            )
        pool_cache = pools if pools is not None else {}
        if group_id not in pool_cache:
            loaded = group.loader()
            if inspect.isawaitable(loaded):
                loaded = await loaded
            pool_cache[group_id] = {
                t.name: t for t in loaded if getattr(t, "visible_to_llm", True)
            }
        pool = pool_cache[group_id]
        raw_names = args.get("tool_names")
        if "tool_names" in args and raw_names is not None:
            if isinstance(raw_names, str) or not isinstance(raw_names, (list, tuple)):
                return (
                    f"tool_call: load_tools(group_id={group_id!r})\n"
                    "result: tool_names must be a list of strings"
                )
            requested = [str(name) for name in raw_names]
            unknown = [name for name in requested if name not in pool]
            if unknown:
                names = ", ".join(sorted(pool)) or "(none)"
                return (
                    f"tool_call: load_tools(group_id={group_id!r})\n"
                    f"result: Unknown tool(s) {', '.join(unknown)!r}. "
                    f"Available: {names}"
                )
        else:
            requested = list(pool)
        loaded_groups[group_id] = {name: pool[name] for name in requested}
        schemas = "\n".join(
            f"- {pool[n].name}: {pool[n].description}\n"
            f"  args: {json.dumps(pool[n].schema, ensure_ascii=False)}"
            for n in requested
        )
        return (
            f"tool_call: load_tools(group_id={group_id!r})\n"
            f"result: Loaded. These tools are now available:\n{schemas}"
        )

    def _deferred_groups_block(self, loaded_groups: dict[str, dict[str, Tool]]) -> str:
        remaining = [
            g for g in self.deferred_tool_groups if g.group_id not in loaded_groups
        ]
        if not remaining:
            return ""
        catalog = "\n".join(
            f"- {g.group_id} — {g.display_name}: {g.description} "
            f"({len(g.tool_names)} tools: {', '.join(g.tool_names)})"
            for g in remaining
        )
        return (
            "\nTool groups available on demand (schemas hidden until loaded, "
            "to save context):\n"
            f"{catalog}\n\n"
            "Load a group before using its tools: "
            '{"type":"tool_call","tool":"load_tools","args":{"group_id":"<id>"}}\n'
        )

    def _system_prompt(
        self,
        available: dict[str, Tool] | None = None,
        loaded_groups: dict[str, dict[str, Tool]] | None = None,
        *,
        catalog: ToolCatalog | None = None,
    ) -> str:
        tools = available if available is not None else self.tools
        usable = [
            t
            for t in tools.values()
            if not t.destructive and getattr(t, "visible_to_llm", True)
        ]
        schemas = "\n".join(
            f"- {t.name}: {t.description}\n  args: {json.dumps(t.schema, ensure_ascii=False)}"
            for t in usable
        )
        if catalog is not None:
            groups_block = catalog.render_groups()
        else:
            groups_block = (
                self._deferred_groups_block(loaded_groups or {})
                if self.deferred_tool_groups
                else ""
            )
        return (
            f"{self.system}\n\n"
            f"Available tools:\n{schemas}\n"
            f"{groups_block}\n"
            "You work in a loop, one step at a time. Each step reply with strict "
            "JSON matching this schema: "
            '{"type":"tool_call","tool":"<name>","args":{...}} — call a tool, or '
            '{"type":"answer","text":"..."} — final answer.\n'
            "Rules:\n"
            "- Call at most one tool per step, and never call the same tool twice "
            "in a row.\n"
            "- After a tool result, give the final answer on the next step, unless "
            "the result is clearly insufficient.\n"
            "- Call a tool only when you lack the information; finish within at "
            "most 3 tool calls — prefer answering over extra calls."
        )

    @staticmethod
    def _user_prompt(goal: str, history: list[str]) -> str:
        results = "\n\n".join(history)
        return f"Goal: {goal}\n\nTool results so far:\n{results or '—'}"


class NativeToolUse(ToolUse):
    """`ToolUse` with provider-native tool calls (and textual fallback).

    Equivalent to `ToolUse(..., mode="native")`; use `mode="auto"` when an
    unsupported provider should still fall back to the JSON tool loop.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("mode", "native")
        super().__init__(*args, **kwargs)
