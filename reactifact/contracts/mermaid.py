"""Mermaid renderers for typed Flow contracts."""

from __future__ import annotations

from typing import Any

from .models import AgentContract, ContractReport
from .ports import (
    _edge_label,
    _group_inputs,
    _group_outputs,
    _group_signature,
    _report_stages,
    _slug,
)


def _mermaid_escape(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").replace('"', "'")


def report_to_mermaid(
    report: ContractReport,
    *,
    max_nodes: int | None = None,
    max_edges: int | None = None,
    view: str = "flow",
) -> str:
    """A static typed-Flow graph (or artifact-only transition view)."""

    if view == "artifacts":
        if report.wiring is not None:
            return report.wiring.to_mermaid()
        return 'flowchart LR\n    EMPTY["no wiring"]'
    if view != "flow":
        raise ValueError("view must be 'flow' or 'artifacts'")
    lines = ["flowchart LR"]
    artifact_ids: dict[str, str] = {}
    edges = 0
    truncated = False
    stages = _report_stages(report)
    staged = bool(stages)
    by_stage: dict[str, list[AgentContract]] = {stage.name: [] for stage in stages}
    unstaged: list[AgentContract] = []
    for group in report.agents:
        if staged and group.stage in by_stage:
            by_stage[group.stage].append(group)
        else:
            unstaged.append(group)
    node_ids = {group.name: f"N{i}" for i, group in enumerate(report.agents)}

    def node_label(group: AgentContract) -> str:
        signature = _group_signature(group)
        label = group.name
        if signature:
            label += f"<br/>{signature}"
        return _mermaid_escape(label)

    declared = 0
    declared_nodes: set[str] = set()

    def at_node_limit() -> bool:
        nonlocal declared
        return max_nodes is not None and declared + len(artifact_ids) >= max_nodes

    for stage in stages:
        members = by_stage.get(stage.name, [])
        if not members:
            continue
        meta = f"stage {stage.name} · wake {stage.wake}"
        if stage.reopen:
            meta += " · reopen"
        lines.append(f'    subgraph ST{stage.order}["{_mermaid_escape(meta)}"]')
        for group in members:
            if at_node_limit():
                truncated = True
                continue
            declared += 1
            declared_nodes.add(group.name)
            lines.append(f'        {node_ids[group.name]}["{node_label(group)}"]')
        lines.append("    end")
    for group in unstaged:
        if at_node_limit():
            truncated = True
            continue
        declared += 1
        aid = node_ids[group.name]
        if not staged:
            aid = f"G{list(node_ids).index(group.name)}"
        declared_nodes.add(group.name)
        lines.append(f'    {aid}["{node_label(group)}"]')

    def artifact_node(name: str) -> str | None:
        node = artifact_ids.get(name)
        if node is not None:
            return node
        if at_node_limit():
            return None
        node = f"A{len(artifact_ids)}"
        artifact_ids[name] = node
        lines.append(f'    {node}["{_mermaid_escape(name)}"]')
        return node

    def add_edge(source: str | None, target: str | None, label: str) -> None:
        nonlocal edges, truncated
        if source is None or target is None:
            truncated = True
            return
        if max_edges is not None and edges >= max_edges:
            truncated = True
            return
        lines.append(f"    {source} -.->|{_mermaid_escape(label)}| {target}")
        edges += 1

    seen_edges: set[tuple[str, str, str]] = set()
    for group in report.agents:
        aid = node_ids[group.name]
        if not staged:
            aid = f"G{list(node_ids).index(group.name)}"
        for port in _group_inputs(group):
            source = artifact_node(port.artifact)
            label = _edge_label(port, input_port=True)
            key = (source or "", aid, label)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            add_edge(source, aid, label)
        for port in _group_outputs(group):
            target = artifact_node(port.artifact)
            label = _edge_label(port, input_port=False)
            key = (aid, target or "", label)
            if key in seen_edges:
                continue
            seen_edges.add(key)
            add_edge(aid, target, label)
    for index, group in enumerate(report.agents):
        if group.name not in declared_nodes:
            continue
        aid = node_ids[group.name]
        if not staged:
            aid = f"G{index}"
        lines.append(f'    click {aid} href "#group-{_slug(group.name)}"')
    for name, aid in artifact_ids.items():
        lines.append(f'    click {aid} href "#artifact-{_slug(name)}"')
    if truncated:
        lines.append('    TRUNC["… graph truncated …"]')
    return "\n".join(lines)


__all__ = ["report_to_mermaid"]
