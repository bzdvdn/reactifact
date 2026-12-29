"""Typed-port agent recipes built on ``Flow``.

A recipe is an ordinary builder function over explicit ports:

    report_port = create_tool_agent(
        flow,
        source=problem_port,
        output=Report,
        system="...",
        tools=[...],
        finish=build_report,
        hitl=True,
        name="specialist",
    )

The tool loop is compiled directly onto the native Flow scheduler: one Flow
node runs the loop (blocking or HITL) and returns typed artifacts, and the
optional ``finish`` node turns its ``ToolAnswer`` into the domain output.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from functools import reduce
from operator import or_
from typing import Any, TypeVar, cast

from pydantic import BaseModel

from ..artifacts import Artifact
from ..context import Context
from ..effects import current_effects
from ..events import Event, EventType
from ..flow import Flow, FlowStage, Port
from ..interrupt import PendingQuestion
from ..tools import Tool, ToolPolicy
from ..tools.use import Observation, ToolAnswer, ToolUse, ToolUseHITL

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)


def _source_port(source: Port[InputT]) -> Port[Any]:
    if hasattr(source, "created") and not hasattr(source, "base_model"):
        return cast(Port[Any], cast(Any, source).created)
    return cast(Port[Any], source)


def _source_model(port: Port[Any]) -> type[BaseModel]:
    model = getattr(port, "base_model", None)
    if isinstance(model, type) and issubclass(model, BaseModel):
        return model
    raise TypeError(
        "create_tool_agent: source port must carry a concrete BaseModel type"
    )


def _artifact_annotation(model: Any) -> Any:
    artifact: Any = Artifact
    return artifact[model] | None


def _return_annotation(*models: type[BaseModel]) -> Any:
    artifact: Any = Artifact
    items = [artifact[model] for model in models]
    item: Any = reduce(or_, items) if len(items) > 1 else items[0]
    list_type: Any = list
    return list_type[item] | None


def _mount_tool_loop(
    flow: Flow | FlowStage,
    *,
    name: str,
    source: Port[Any],
    hitl: bool,
    system: str,
    tools: Sequence[Tool],
    max_steps: int,
    max_asks: int | None,
    max_approvals: int | None,
    approval_schema: Mapping[str, Any] | type | None,
    tool_policy: ToolPolicy | None,
    resume_announce: Callable[[str], str] | None,
    temperature: float | None,
    max_tokens: int | None,
    priority: int | None,
    concurrency_limit: int | None,
    capabilities: Sequence[str] | None,
    retry: Any | None,
    timeout: float | None,
    mode: str = "json",
    deferred_tool_groups: Sequence[Any] = (),
    max_observation_chars: int | None = None,
    query_id_of: Callable[[Any], str] | None = None,
    goal_of: Callable[..., str] | None = None,
    tool_output_redactor: Callable[..., str] | None = None,
    native_answer_ok: Callable[[str], bool] | None = None,
    answer_id: Any | None = None,
    answer_id_of: Callable[..., str | None] | None = None,
    on_event: Callable[[str, dict[str, Any]], Any] | None = None,
    on_typed_event: Callable[[Any], Any] | None = None,
) -> Port[ToolAnswer]:
    loop: Any
    if hitl:
        if (
            mode != "json"
            or deferred_tool_groups
            or native_answer_ok is not None
            or on_event is not None
            or on_typed_event is not None
        ):
            raise TypeError(
                "create_tool_agent: mode/native_answer_ok/on_event/"
                "on_typed_event/deferred_tool_groups require hitl=False"
            )
        loop = ToolUseHITL(
            system,
            tools,
            name=name,
            max_steps=max_steps,
            max_asks=max_asks if max_asks is not None else 2,
            max_approvals=max_approvals if max_approvals is not None else 3,
            approval_schema=approval_schema,
            tool_policy=tool_policy,
            resume_announce=resume_announce,
            temperature=temperature,
            max_tokens=max_tokens,
            max_observation_chars=max_observation_chars,
            query_id_of=query_id_of,
            goal_of=goal_of,
            tool_output_redactor=tool_output_redactor,
            answer_id=answer_id,
            answer_id_of=answer_id_of,
        )
    else:
        if (
            resume_announce is not None
            or max_asks is not None
            or max_approvals is not None
            or approval_schema is not None
            or tool_policy is not None
        ):
            raise TypeError(
                "create_tool_agent: resume_announce/max_asks/max_approvals/"
                "approval_schema/tool_policy require hitl=True"
            )
        loop = ToolUse(
            system,
            tools,
            name=name,
            max_steps=max_steps,
            temperature=temperature,
            max_tokens=max_tokens,
            deferred_tool_groups=deferred_tool_groups,
            mode=mode,  # type: ignore[arg-type]
            max_observation_chars=max_observation_chars,
            query_id_of=query_id_of,
            goal_of=goal_of,
            tool_output_redactor=tool_output_redactor,
            native_answer_ok=native_answer_ok,
            answer_id=answer_id,
            answer_id_of=answer_id_of,
            on_event=on_event,
            on_typed_event=on_typed_event,
        )

    source_port = _source_port(source)
    source_model = _source_model(source_port)
    node_name = f"{name}:tool"
    node_kwargs: dict[str, Any] = {
        "name": node_name,
        "provenance": None,
    }
    for key, value in (
        ("priority", priority),
        ("concurrency_limit", concurrency_limit),
        ("capabilities", capabilities),
        ("retry", retry),
        ("timeout", timeout),
    ):
        if value is not None:
            node_kwargs[key] = value

    if hitl:

        async def run_tool(
            context: Context,
            trigger_art: Artifact[Any] | None,
        ) -> None:
            if trigger_art is None:
                return
            effects = current_effects()
            if effects is None:
                return
            event = Event(
                EventType.ARTIFACT_CREATED,
                type(trigger_art.data),
                trigger_art.id,
            )
            await loop.run(context, effects, event, trigger_art)

        run_tool._reactifact_tools = loop.tools  # type: ignore[attr-defined]
        union_model: Any = reduce(or_, [source_model, Observation, PendingQuestion])
        run_tool.__annotations__ = {
            "context": Context,
            "trigger_art": _artifact_annotation(union_model),
            "return": _return_annotation(ToolAnswer, Observation, PendingQuestion),
        }
        obs_port = flow.watch(Observation, name=f"{name}:observation").where(
            lambda obs: obs.agent == name
        )
        question_port = flow.watch(
            PendingQuestion, name=f"{name}:question"
        ).changed.where(
            lambda question: bool(
                question.answered and question.notes.get("agent") == name
            )
        )
        wake = flow.any_of(source_port, obs_port, question_port)
        node = flow.node(
            run_tool,
            inputs={"trigger_art": wake},
            **node_kwargs,
        )
    else:

        async def run_tool(
            context: Context,
            trigger_art: Artifact[Any] | None,
        ) -> None:
            if trigger_art is None:
                return
            effects = current_effects()
            if effects is None:
                return
            await loop.run(context, effects, trigger_art)

        run_tool._reactifact_tools = loop.tools  # type: ignore[attr-defined]
        run_tool.__annotations__ = {
            "context": Context,
            "trigger_art": _artifact_annotation(source_model),
            "return": _return_annotation(ToolAnswer),
        }
        node = flow.node(
            run_tool,
            inputs={"trigger_art": source_port},
            **node_kwargs,
        )
    return node.case(ToolAnswer)


def create_tool_agent(
    flow: Flow | FlowStage,
    *,
    name: str,
    source: Port[InputT],
    output: type[OutputT],
    finish: Callable[..., Any] | None = None,
    system: str = "",
    tools: Sequence[Tool] = (),
    hitl: bool = False,
    max_steps: int = 8,
    max_asks: int | None = None,
    max_approvals: int | None = None,
    approval_schema: Mapping[str, Any] | type | None = None,
    tool_policy: ToolPolicy | None = None,
    resume_announce: Callable[[str], str] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    capabilities: Sequence[str] | None = None,
    retry: Any | None = None,
    timeout: float | None = None,
    mode: str = "json",
    deferred_tool_groups: Sequence[Any] = (),
    max_observation_chars: int | None = None,
    query_id_of: Callable[[Any], str] | None = None,
    goal_of: Callable[..., str] | None = None,
    tool_output_redactor: Callable[..., str] | None = None,
    native_answer_ok: Callable[[str], bool] | None = None,
    answer_id: Any | None = None,
    answer_id_of: Callable[..., str | None] | None = None,
    on_event: Callable[[str, dict[str, Any]], Any] | None = None,
    on_typed_event: Callable[[Any], Any] | None = None,
) -> Port[OutputT]:
    """Mount an LLM tool loop from ``source`` and expose its typed output port.

    ``finish`` is the typed callable that turns the loop's ``ToolAnswer`` into
    ``output``; for example a domain report builder. With ``finish=None`` the
    loop's typed ``ToolAnswer`` port is returned directly (``output`` must be
    ``ToolAnswer``).

    With ``hitl=True``, ``approval_schema=`` (a Pydantic model or JSON Schema
    mapping) attaches a form schema to destructive-tool approval questions;
    the typed answer must contain a boolean ``approved`` field. ``tool_policy=``
    (also ``hitl=True`` only) bridges a declarative ``ToolPolicy`` into the HITL
    loop: ``"approve"`` decisions become approval questions, ``"deny"``
    decisions become blocked observations, and ``"allow"`` runs the call.
    """
    if finish is not None and not callable(finish):
        raise TypeError(f"create_tool_agent {name!r}: finish must be a typed callable")
    if finish is None and output is not ToolAnswer:
        raise TypeError(
            f"create_tool_agent {name!r}: output={output.__name__} needs finish="
        )

    tool_port = _mount_tool_loop(
        flow,
        name=name,
        source=source,
        hitl=hitl,
        system=system,
        tools=tools,
        max_steps=max_steps,
        max_asks=max_asks,
        max_approvals=max_approvals,
        approval_schema=approval_schema,
        tool_policy=tool_policy,
        resume_announce=resume_announce,
        temperature=temperature,
        max_tokens=max_tokens,
        priority=priority,
        concurrency_limit=concurrency_limit,
        capabilities=capabilities,
        retry=retry,
        timeout=timeout,
        mode=mode,
        deferred_tool_groups=deferred_tool_groups,
        max_observation_chars=max_observation_chars,
        query_id_of=query_id_of,
        goal_of=goal_of,
        tool_output_redactor=tool_output_redactor,
        native_answer_ok=native_answer_ok,
        answer_id=answer_id,
        answer_id_of=answer_id_of,
        on_event=on_event,
        on_typed_event=on_typed_event,
    )
    if finish is None:
        return cast(Port[OutputT], tool_port)

    answer_port = tool_port.where(lambda answer: getattr(answer, "agent", None) == name)
    signature = inspect.signature(finish)
    names = [
        parameter.name
        for parameter in signature.parameters.values()
        if parameter.name not in {"context", "resources"}
    ]
    if "answer" in names:
        param = "answer"
    elif len(names) == 1:
        param = names[0]
    else:
        raise TypeError(
            f"create_tool_agent {name!r}: finish must take one ToolAnswer "
            f"parameter (found {', '.join(names) or 'none'})"
        )
    node = flow.node(
        finish,
        name=f"{name}:finish",
        inputs={param: answer_port},
    )
    return node.case(output)


__all__ = ["create_tool_agent"]
