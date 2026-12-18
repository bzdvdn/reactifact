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

Like LangChain's ``create_agent``, the builder packages a model/tool loop into
a reusable unit; here it mounts onto a ``Flow`` and returns the typed output
port so composition stays explicit and type-checked. ``hitl=True`` uses the
interrupt-capable loop (``PendingQuestion``/``PendingAction`` are terminal
states automatically); ``hitl=False`` uses the blocking tool loop.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from typing import Any, TypeVar, cast

from pydantic import BaseModel

from .._group import HITLToolGroup, ToolUseGroup
from ..flow import Flow, Port
from ..tools import Tool
from ..tools.use import ToolAnswer

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)


def create_tool_agent(
    flow: Flow,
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
    resume_announce: Callable[[str], str] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    priority: int | None = None,
    concurrency_limit: int | None = None,
    capabilities: Sequence[str] | None = None,
    retry: Any | None = None,
    timeout: float | None = None,
) -> Port[OutputT]:
    """Mount an LLM tool loop from ``source`` and expose its typed output port.

    ``finish`` is the typed callable that turns the loop's ``ToolAnswer`` into
    ``output``; for example a domain report builder. With ``finish=None`` the
    loop's typed ``ToolAnswer`` port is returned directly (``output`` must be
    ``ToolAnswer``).
    """
    if finish is not None and not callable(finish):
        raise TypeError(f"create_tool_agent {name!r}: finish must be a typed callable")
    if finish is None and output is not ToolAnswer:
        raise TypeError(
            f"create_tool_agent {name!r}: output={output.__name__} needs finish="
        )

    options: dict[str, Any] = {
        "name": name,
        "system": system,
        "tools": list(tools),
        "max_steps": max_steps,
    }
    for key, value in (
        ("temperature", temperature),
        ("max_tokens", max_tokens),
        ("priority", priority),
        ("concurrency_limit", concurrency_limit),
        ("capabilities", capabilities),
        ("retry", retry),
        ("timeout", timeout),
    ):
        if value is not None:
            options[key] = value

    unit: HITLToolGroup | ToolUseGroup
    if hitl:
        if max_asks is not None:
            options["max_asks"] = max_asks
        if max_approvals is not None:
            options["max_approvals"] = max_approvals
        if resume_announce is not None:
            options["resume_announce"] = resume_announce
        unit = HITLToolGroup(**options)
    else:
        if resume_announce is not None or max_asks is not None:
            raise TypeError(
                "create_tool_agent: resume_announce/max_asks require hitl=True"
            )
        unit = ToolUseGroup(**options)
    tool_port = flow._include_recipe(
        unit,
        source=source,
        output_type=ToolAnswer,
        name=name,
    )
    if finish is None:
        return cast(Port[OutputT], tool_port)

    llm_name = unit.llm_name
    answer_port = tool_port.where(
        lambda answer: getattr(answer, "agent", None) == llm_name
    )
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
