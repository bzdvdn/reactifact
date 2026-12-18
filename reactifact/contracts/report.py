"""Static contracts for agents: steps, consumes/produces and tools.

This is the OpenAPI-shaped view of a reactifact graph: not a run trace, but the
declared surface a module exposes. It is intentionally read-only and
deterministic — `reactifact contracts <module>` renders Markdown/JSON from the
same `Group` objects the runtime uses, so docs cannot drift from code.
"""

from __future__ import annotations

import base64
import html as _html
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..branching.cases import case_label, case_matches
from ..consume import Consume, CorrelatedConsume
from ..flow.specs import SelectSpec
from ..selector import describe_condition

if TYPE_CHECKING:
    from .wiring import WiringReport


@dataclass(frozen=True)
class ConsumeContract:
    artifact: str
    kind: str = "Consume"
    wakes: bool = True
    condition: str = ""
    debounce: bool = False
    include_subclasses: bool = False


@dataclass(frozen=True)
class ToolContract:
    name: str
    description: str = ""
    destructive: bool = False
    timeout: float | None = None
    retry: dict[str, Any] | None = None
    schema: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StepContract:
    name: str
    kind: str
    on: tuple[ConsumeContract, ...] = ()
    consumes: tuple[ConsumeContract, ...] = ()
    produces: tuple[str, ...] = ()
    deletes: tuple[str, ...] = ()
    tools: tuple[ToolContract, ...] = ()
    priority: int = 0
    timeout: float | None = None
    retry: dict[str, Any] | None = None
    reads: tuple[SelectSpec, ...] = ()


@dataclass(frozen=True)
class AgentContract:
    name: str
    kind: str
    stage: str = ""
    consumes: tuple[ConsumeContract, ...] = ()
    produces: tuple[str, ...] = ()
    deletes: tuple[str, ...] = ()
    steps: tuple[StepContract, ...] = ()


@dataclass(frozen=True)
class BranchCaseContract:
    case: str
    outputs: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    default: bool = False


@dataclass(frozen=True)
class BranchContract:
    name: str
    on: str
    cases: tuple[BranchCaseContract, ...] = ()
    default: str | None = None


@dataclass(frozen=True)
class ContractReport:
    """The declared contract of one or more `Group`s.

    `seed_schema` / `answer_schema` are optional JSON Schemas attached by
    `Pipeline.describe()`; a plain `describe_contracts()` call leaves them
    `None`, so existing callers and pages are unchanged.

    The dataclass field and JSON key are `agents`.
    """

    agents: tuple[AgentContract, ...] = ()
    seed_schema: dict[str, Any] | None = None
    answer_schema: dict[str, Any] | None = None
    branches: tuple[BranchContract, ...] = ()
    #: The reading view (`Pipeline.wiring()`/`build_wiring`), when available.
    wiring: WiringReport | None = None

    def to_dict(self) -> dict[str, Any]:
        groups = [_group_dict(group) for group in self.agents]
        payload: dict[str, Any] = {"agents": groups}
        if self.seed_schema is not None:
            payload["seed"] = self.seed_schema
        if self.answer_schema is not None:
            payload["answer"] = self.answer_schema
        if self.branches:
            payload["branches"] = [_branch_dict(branch) for branch in self.branches]
        if self.wiring is not None:
            payload["wiring"] = self.wiring.to_dict()
        return payload

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def to_mermaid(
        self,
        *,
        max_nodes: int | None = None,
        max_edges: int | None = None,
    ) -> str:
        """A group/artifact connection graph (static, no run state)."""
        lines = ["flowchart LR"]
        artifact_ids: dict[str, str] = {}
        edges = 0
        truncated = False

        def at_node_limit() -> bool:
            return (
                max_nodes is not None and len(artifact_ids) + groups_seen >= max_nodes
            )

        group_names = {
            f"G{index}": group.name for index, group in enumerate(self.agents)
        }
        group_ids = {group.name: f"G{index}" for index, group in enumerate(self.agents)}
        branch_group_ids: set[str] = set()
        for branch_index, branch in enumerate(self.branches):
            label = f"branch {branch.name} · on {branch.on}"
            if branch.default is not None:
                label += f" · default {branch.default}"
            lines.append(f'    subgraph B{branch_index}["{_mermaid_escape(label)}"]')
            for case_index, case in enumerate(branch.cases):
                case_ids = [
                    group_ids[name] for name in case.agents if name in group_ids
                ]
                if not case_ids:
                    continue
                lines.append(
                    f'      subgraph C{branch_index}_{case_index}["'
                    f'{_mermaid_escape(case.case)}"]'
                )
                for group_id in case_ids:
                    if group_id in branch_group_ids:
                        continue
                    branch_group_ids.add(group_id)
                    lines.append(
                        f'        {group_id}["'
                        f'{_mermaid_escape(group_names[group_id])}"]'
                    )
                lines.append("      end")
            lines.append("    end")

        groups_seen = 0
        for index, group in enumerate(self.agents):
            if at_node_limit():
                truncated = True
                break
            group_id = f"G{index}"
            if group_id not in branch_group_ids:
                lines.append(f'    {group_id}["{_mermaid_escape(group.name)}"]')
            groups_seen += 1
            consumes = list(
                dict.fromkeys(
                    item.artifact
                    for item in (
                        *group.consumes,
                        *(item for step in group.steps for item in step.consumes),
                    )
                )
            )
            for name in consumes:
                is_new = name not in artifact_ids
                if is_new and at_node_limit():
                    truncated = True
                    continue
                artifact_id = _artifact_node_id(lines, artifact_ids, name)
                if max_edges is not None and edges >= max_edges:
                    truncated = True
                    continue
                lines.append(f"    {artifact_id} -.->|consumes| {group_id}")
                edges += 1
            for name in group.produces:
                is_new = name not in artifact_ids
                if is_new and at_node_limit():
                    truncated = True
                    continue
                artifact_id = _artifact_node_id(lines, artifact_ids, name)
                if max_edges is not None and edges >= max_edges:
                    truncated = True
                    continue
                lines.append(f"    {group_id} ==>|produces| {artifact_id}")
                edges += 1
        if truncated:
            lines.append('    TRUNC["… graph truncated …"]')
        return "\n".join(lines)

    def to_html(self, *, title: str = "reactifact contracts") -> str:
        """A self-contained HTML page (no external CSS/JS, dark-mode aware)."""
        groups = "".join(_group_html(group) for group in self.agents)
        if not groups:
            groups = '<p class="empty">No nodes.</p>'
        template_dir = Path(__file__).resolve().parent / "templates"
        template = (template_dir / "contracts.html").read_text(encoding="utf-8")
        favicon = base64.b64encode((template_dir / "favicon.svg").read_bytes()).decode(
            "ascii"
        )
        steps = sum(len(group.steps) for group in self.agents)
        tools = sum(len(step.tools) for group in self.agents for step in group.steps)
        stages = sorted({group.stage for group in self.agents if group.stage})
        summary = (
            f"<span><b>{len(self.agents)}</b> nodes</span>"
            + (f"<span><b>{len(stages)}</b> stages</span>" if stages else "")
            + f"<span><b>{steps}</b> steps</span>"
            f"<span><b>{tools}</b> tools</span>"
        )
        wiring_html = (
            self.wiring.to_html()
            if self.wiring is not None
            else '<p class="empty">No wiring.</p>'
        )
        wiring_graph = (
            _html.escape(self.wiring.to_mermaid())
            if self.wiring is not None
            else "flowchart LR"
        )
        return (
            template.replace("__TITLE__", _html.escape(title))
            .replace("__FAVICON__", favicon)
            .replace("__SUMMARY__", summary)
            .replace("__WIRING__", wiring_html)
            .replace("__WIRING_GRAPH__", wiring_graph)
            .replace(
                "__GRAPH__",
                _html.escape(self.to_mermaid(max_nodes=160, max_edges=320)),
            )
            .replace("__GROUPS__", groups)
        )

    def to_markdown(self) -> str:
        lines = ["# reactifact contracts", ""]
        if self.wiring is not None:
            lines.extend(["## Wiring", "", self.wiring.to_markdown(heading=3), ""])
        if self.branches:
            lines.extend(["## Branches", ""])
            for branch in self.branches:
                default = f", default `{branch.default}`" if branch.default else ""
                lines.append(f"### `{branch.name}` (on `{branch.on}`{default})")
                for case in branch.cases:
                    outputs = ", ".join(f"`{name}`" for name in case.outputs)
                    agents = ", ".join(f"`{name}`" for name in case.agents)
                    detail = f" → {outputs}" if outputs else ""
                    if agents:
                        detail += f" [{agents}]"
                    lines.append(f"- `{case.case}`{detail}")
                lines.append("")
        if not self.agents:
            lines.append("_No agents._")
            return "\n".join(lines) + "\n"
        for group in self.agents:
            lines.extend(
                [
                    f"## `{group.name}` ({group.kind})",
                    "",
                ]
            )
            if group.consumes:
                lines.append(f"- consumes: {_join_consumes(group.consumes)}")
            for step in group.steps:
                lines.append(f"### `{step.name}` ({step.kind})")
                if step.on:
                    lines.append(f"- on: {_join_consumes(step.on)}")
                if step.consumes:
                    lines.append(f"- consumes: {_join_consumes(step.consumes)}")
                if step.produces:
                    lines.append(
                        "- produces: "
                        + ", ".join(f"`{name}`" for name in step.produces)
                    )
                if step.deletes:
                    lines.append(
                        "- deletes: " + ", ".join(f"`{name}`" for name in step.deletes)
                    )
                if step.tools:
                    lines.append("- tools:")
                    for tool in step.tools:
                        flags = " (destructive)" if tool.destructive else ""
                        desc = f" — {tool.description}" if tool.description else ""
                        lines.append(f"  - `{tool.name}`{flags}{desc}")
                if step.timeout is not None:
                    lines.append(f"- timeout: {step.timeout:g}s")
                if step.retry is not None:
                    lines.append(
                        "- retry: "
                        + ", ".join(f"{k}={v}" for k, v in step.retry.items())
                    )
                lines.append("")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def _type_name(value: Any) -> str:
    return getattr(value, "__name__", str(value))


def _retry_dict(policy: Any) -> dict[str, Any] | None:
    if policy is None:
        return None
    return {
        "max_attempts": getattr(policy, "max_attempts", None),
        "backoff": getattr(policy, "backoff", None),
        "max_backoff": getattr(policy, "max_backoff", None),
    }


def _consume_contract(value: Any) -> ConsumeContract:
    if isinstance(value, CorrelatedConsume):
        return ConsumeContract(
            artifact=" & ".join(_type_name(part) for part in value.require),
            kind=type(value).__name__,
            wakes=value.wakes,
            debounce=value.debounce,
        )
    if isinstance(value, Consume):
        condition = value.condition
        return ConsumeContract(
            artifact=_type_name(value.artifact_type),
            kind=type(value).__name__,
            wakes=value.wakes,
            condition=describe_condition(condition),
            debounce=value.debounce,
            include_subclasses=value.include_subclasses,
        )
    return ConsumeContract(artifact=_type_name(value), kind="ArtifactType")


def _consumes(values: Any) -> tuple[ConsumeContract, ...]:
    return tuple(_consume_contract(value) for value in (values or ()))


def _tool_contracts(tools: Any) -> tuple[ToolContract, ...]:
    values = tools.values() if isinstance(tools, dict) else (tools or ())
    result: list[ToolContract] = []
    for tool in values:
        result.append(
            ToolContract(
                name=getattr(tool, "name", type(tool).__name__),
                description=getattr(tool, "description", "") or "",
                destructive=bool(getattr(tool, "destructive", False)),
                timeout=getattr(tool, "timeout", None),
                retry=_retry_dict(getattr(tool, "retry", None)),
                schema=dict(getattr(tool, "schema", {}) or {}),
            )
        )
    return tuple(result)


def _step_contract(step: Any) -> StepContract:
    produces = getattr(step, "produces", None) or ()
    return StepContract(
        name=getattr(step, "name", "") or type(step).__name__,
        kind=type(step).__name__,
        on=(),
        consumes=_consumes(step.gate_specs() or step.wake_specs()),
        produces=tuple(_type_name(item) for item in produces),
        deletes=tuple(
            _type_name(item) for item in (getattr(step, "deletes", None) or ())
        ),
        tools=_tool_contracts(getattr(step, "tools", None)),
        priority=int(getattr(step, "priority", 0) or 0),
        timeout=getattr(step, "timeout", None),
        retry=_retry_dict(getattr(step, "retry", None)),
        reads=step.input_specs(),
    )


def _group_contract(group: Any) -> AgentContract:
    steps = tuple(
        _step_contract(step) for step in (getattr(group, "steps", None) or ())
    )
    produces = tuple(dict.fromkeys(name for step in steps for name in step.produces))
    deletes = tuple(dict.fromkeys(name for step in steps for name in step.deletes))
    return AgentContract(
        name=getattr(group, "name", "") or type(group).__name__,
        kind=type(group).__name__,
        stage=str(getattr(group, "stage", "") or ""),
        consumes=_consumes(getattr(group, "consumes", None)),
        produces=produces,
        deletes=deletes,
        steps=steps,
    )


def _branch_contract(branch: Any) -> BranchContract:
    outputs = getattr(branch, "outputs", {}) or {}
    default = getattr(branch, "default", None)
    cases = tuple(
        BranchCaseContract(
            case=case_label(case),
            outputs=tuple(_type_name(item) for item in outputs.get(case, ())),
            agents=tuple(getattr(agent, "name", "") for agent in case_agents),
            default=default is not None and case_matches(case, default),
        )
        for case, case_agents in (getattr(branch, "cases", {}) or {}).items()
    )
    return BranchContract(
        name=getattr(branch, "name", ""),
        on=_type_name(getattr(branch, "on", "")),
        cases=cases,
        default=case_label(default) if default is not None else None,
    )


def describe_contracts(
    agents: Sequence[Any] | None = None,
    *,
    branches: Sequence[Any] = (),
) -> ContractReport:
    """Describe the declared surface of `agents` (no run, no LLM)."""
    from .wiring import build_wiring

    units = tuple(agents or ())
    return ContractReport(
        agents=tuple(_group_contract(group) for group in units),
        branches=tuple(_branch_contract(branch) for branch in branches),
        wiring=build_wiring(units, infer_roles=True),
    )


def _mermaid_escape(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").replace('"', "'")


def _artifact_node_id(lines: list[str], ids: dict[str, str], name: str) -> str:
    node = ids.get(name)
    if node is None:
        node = f"A{len(ids)}"
        ids[name] = node
        lines.append(f'    {node}["{_mermaid_escape(name)}"]')
    return node


def _chips(values: Sequence[str]) -> str:
    return "".join(
        f'<span class="chip">{_html.escape(value)}</span>' for value in values
    )


def _slug(value: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")
    return out or "item"


def _search_attr(*parts: str) -> str:
    return _html.escape(" ".join(part for part in parts if part), quote=True)


def _io_block(label: str, values: Sequence[str]) -> str:
    if not values:
        return ""
    return (
        f'<div><div class="io-label">{_html.escape(label)}</div>'
        f'<div class="chips">{_chips(values)}</div></div>'
    )


def _branch_dict(branch: BranchContract) -> dict[str, Any]:
    return {
        "name": branch.name,
        "on": branch.on,
        "default": branch.default,
        "cases": [
            {
                "case": case.case,
                "outputs": list(case.outputs),
                "agents": list(case.agents),
                "default": case.default,
            }
            for case in branch.cases
        ],
    }


def _branches_html(branches: Sequence[BranchContract]) -> str:
    if not branches:
        return ""
    rows: list[str] = []
    for branch in branches:
        default = f", default `{branch.default}`" if branch.default else ""
        cases = "".join(
            f'<span class="chip">{_html.escape(case.case)}</span>'
            for case in branch.cases
        )
        rows.append(
            '<div class="group"><div class="group-head">'
            f"<h2><code>{_html.escape(branch.name)}</code> "
            f'<span class="kind">on {_html.escape(branch.on)}{default}</span></h2>'
            f'<span class="count">{len(branch.cases)} cases</span></div>'
            f'<div class="io"><div><div class="io-label">cases</div>'
            f'<div class="chips">{cases}</div></div></div></div>'
        )
    return "".join(rows)


def _group_html(group: AgentContract) -> str:
    group_id = f"group-{_slug(group.name)}"
    steps = "".join(_step_html(step, group_id) for step in group.steps)
    if not steps:
        steps = '<p class="empty">No steps.</p>'
    consumes = [*group.consumes]
    seen = {item.artifact for item in consumes}
    for step in group.steps:
        for item in step.consumes:
            if item.artifact not in seen:
                seen.add(item.artifact)
                consumes.append(item)
    io = ""
    if consumes or group.produces or group.deletes:
        io = (
            '<div class="tree-io">'
            + _io_block("consumes", [item.artifact for item in consumes])
            + _io_block("produces", list(group.produces))
            + _io_block("deletes", list(group.deletes))
            + "</div>"
        )
    search = _search_attr(
        group.name,
        group.kind,
        *(item.artifact for item in consumes),
        *group.produces,
        *group.deletes,
        *(step.name for step in group.steps),
        *(step.kind for step in group.steps),
        *(tool.name for step in group.steps for tool in step.tools),
    )
    return (
        f'<details class="group tree-group" id="{group_id}" open data-search="{search}">'
        '<summary class="tree-row group-row">'
        f'<span class="tree-name"><code>{_html.escape(group.name)}</code></span>'
        f'<a class="anchor" href="#{group_id}" onclick="event.stopPropagation()" title="link to node">#</a>'
        f'<span class="badge accent">{_html.escape(group.kind)}</span>'
        + (
            f'<span class="badge stage">stage {_html.escape(group.stage)}</span>'
            if group.stage
            else ""
        )
        + '<span class="spacer"></span>'
        f'<span class="count">{len(group.steps)} step(s)</span>'
        "</summary>"
        f'<div class="tree-children">{io}{steps}</div>'
        "</details>"
    )


def _step_html(step: StepContract, group_id: str = "group") -> str:
    on = [item.artifact for item in step.on]
    consumes = [
        item.artifact + ("" if item.wakes else " · read-only") for item in step.consumes
    ]
    meta: list[str] = []
    if step.timeout is not None:
        meta.append(f"timeout {step.timeout:g}s")
    if step.priority:
        meta.append(f"priority {step.priority}")
    if step.retry is not None:
        meta.append("retry " + ", ".join(f"{k}={v}" for k, v in step.retry.items()))
    meta_html = (
        '<div class="tree-meta">'
        + "".join(f'<span class="pill">{_html.escape(item)}</span>' for item in meta)
        + "</div>"
        if meta
        else ""
    )
    io = ""
    if on or consumes or step.produces or step.deletes:
        io = (
            '<div class="tree-io">'
            + _io_block("on", on)
            + _io_block("consumes", consumes)
            + _io_block("produces", list(step.produces))
            + _io_block("deletes", list(step.deletes))
            + "</div>"
        )
    tools = ""
    if step.tools:
        items = []
        for tool in step.tools:
            flags = (
                '<span class="badge accent">destructive</span>'
                if tool.destructive
                else ""
            )
            desc = (
                f'<span class="tool-desc">{_html.escape(tool.description)}</span>'
                if tool.description
                else ""
            )
            schema = ""
            if tool.schema:
                schema = (
                    '<details class="tree-schema"><summary>schema</summary><pre>'
                    + _html.escape(
                        json.dumps(tool.schema, ensure_ascii=False, indent=2)
                    )
                    + "</pre></details>"
                )
            items.append(
                '<div class="tree-tool">'
                f"<code>{_html.escape(tool.name)}</code>{flags}{desc}{schema}</div>"
            )
        tools = (
            '<div class="tree-tools"><div class="io-label">tools</div>'
            + "".join(items)
            + "</div>"
        )
    search = _search_attr(
        step.name,
        step.kind,
        *on,
        *consumes,
        *step.produces,
        *step.deletes,
        *(tool.name for tool in step.tools),
        *(tool.description for tool in step.tools),
    )
    step_id = f"{group_id}-step-{_slug(step.name)}"
    return (
        f'<details class="step tree-step" id="{step_id}" open data-search="{search}">'
        '<summary class="tree-row step-row">'
        f'<span class="tree-name"><code>{_html.escape(step.name)}</code></span>'
        f'<a class="anchor" href="#{step_id}" onclick="event.stopPropagation()" title="link to step">#</a>'
        f'<span class="kind">{_html.escape(step.kind)}</span>'
        '<span class="spacer"></span>'
        + (
            f'<span class="count">{len(step.tools)} tool(s)</span>'
            if step.tools
            else ""
        )
        + "</summary>"
        f'<div class="tree-children">{meta_html}{io}{tools}</div>'
        "</details>"
    )


def _join_consumes(consumes: Sequence[ConsumeContract]) -> str:
    parts: list[str] = []
    for consume in consumes:
        suffix = "" if consume.wakes else " (read-only)"
        if consume.condition:
            suffix += f" when {consume.condition}"
        parts.append(f"`{consume.artifact}`{suffix}")
    return ", ".join(parts)


def _read_dict(read: SelectSpec) -> dict[str, Any]:
    return {
        "artifact": read.artifact,
        "mode": read.mode,
        "events": list(read.events),
        "condition": read.condition,
        "condition_data": read.condition_data,
        "include_subclasses": read.include_subclasses,
        "unscoped": read.unscoped,
        "idempotent": read.idempotent,
        "after_delete": read.after_delete,
        "read_only": read.read_only,
        "gate": read.gate,
        "gate_source": read.gate_source,
        "required": read.required,
        "debounce": read.debounce,
    }


def _group_dict(group: AgentContract) -> dict[str, Any]:
    return {
        "name": group.name,
        "kind": group.kind,
        "stage": group.stage,
        "consumes": [_consume_dict(item) for item in group.consumes],
        "produces": list(group.produces),
        "deletes": list(group.deletes),
        "steps": [
            {
                "name": step.name,
                "kind": step.kind,
                "on": [_consume_dict(item) for item in step.on],
                "consumes": [_consume_dict(item) for item in step.consumes],
                "produces": list(step.produces),
                "deletes": list(step.deletes),
                "reads": [_read_dict(item) for item in step.reads],
                "tools": [
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "destructive": tool.destructive,
                        "timeout": tool.timeout,
                        "retry": tool.retry,
                        "schema": tool.schema,
                    }
                    for tool in step.tools
                ],
                "priority": step.priority,
                "timeout": step.timeout,
                "retry": step.retry,
            }
            for step in group.steps
        ],
    }


def _consume_dict(consume: ConsumeContract) -> dict[str, Any]:
    return {
        "artifact": consume.artifact,
        "kind": consume.kind,
        "wakes": consume.wakes,
        "condition": consume.condition,
        "debounce": consume.debounce,
        "include_subclasses": consume.include_subclasses,
    }


__all__ = [
    "AgentContract",
    "ConsumeContract",
    "ContractReport",
    "StepContract",
    "ToolContract",
    "describe_contracts",
]
