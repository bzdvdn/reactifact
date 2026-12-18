"""reactifact.viz — Mermaid diagram renderers (§72).

Pure functions returning Mermaid source strings (no rendering dependency).
Render them anywhere Mermaid works (GitHub, Notion, mermaid.live), or view the
trace diagram directly in the dashboard and the CLI:

    python -m reactifact graph examples.knowledge.agents
    python -m reactifact context <sessions-db>
    python -m reactifact trace traces.db [run_id]

The two "graphs" here are honest to the architecture: `blueprint` is the
*static map* (what agents can consume/produce), `context_to_mermaid` is the
*dynamic state* — artifacts and their provenance relations (§72). There is no
execution graph to draw; the runtime derives execution from state changes.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .branching.cases import case_label
from .consume import Consume
from .context import Context

if TYPE_CHECKING:
    from .tracing.models import RunTrace


def _esc(text: Any) -> str:
    """Mermaid-safe inline label text (quotes/newlines are the danger zone)."""
    return str(text).replace("\r", " ").replace("\n", " ").replace('"', "'").strip()


def _artifact_node(lines: list[str], node_ids: dict[str, str], type_name: str) -> str:
    """Returns (and registers) the mermaid node id for an artifact type."""
    node = node_ids.get(type_name)
    if node is None:
        node = f"ART{len(node_ids)}"
        node_ids[type_name] = node
        lines.append(f'    {node}["{_esc(type_name)}"]')
    return node


def blueprint(
    agents: Sequence[Any],
    *,
    with_stages: bool = True,
    title: str = "reactifact blueprint",
    branches: Sequence[Any] = (),
) -> str:
    """Static map of the system: artifact types = nodes, agents = edges.

    For every unit renders its `consumes` (input edge) and `produces`
    (create edge; a `lifecycle` edge for `StatusMachine`-style produces).
    `branches` groups case agents into labelled subgraphs.
    """
    lines: list[str] = ["flowchart LR"]
    lines.append(f'    subgraph SG["{_esc(title)}"]')
    lines.append("        direction LR")
    node_ids: dict[str, str] = {}
    seen: set[tuple[str, str, str]] = set()
    agent_ids = {id(agent): f"A{i}" for i, agent in enumerate(agents)}
    labels: dict[str, str] = {}
    for i, agent in enumerate(agents):
        steps: list[Any] = list(agent.steps or ())
        agent_label = agent.name or f"agent{i}"
        if with_stages and steps:
            agent_label += "<br/>" + " · ".join(step.name for step in steps)
        labels[f"A{i}"] = agent_label
    branch_group_ids: set[str] = set()
    for branch_index, branch in enumerate(branches):
        default = getattr(branch, "default", None)
        on = getattr(branch, "on", "")
        on_name = getattr(on, "__name__", str(on))
        label = f"branch {getattr(branch, 'name', '')} · on {on_name}"
        if default is not None:
            label += f" · default {case_label(default)}"
        lines.append(f'    subgraph B{branch_index}["{_esc(label)}"]')
        for case_index, (case, members) in enumerate(
            (getattr(branch, "cases", {}) or {}).items()
        ):
            case_ids = [
                agent_ids[id(member)] for member in members if id(member) in agent_ids
            ]
            if not case_ids:
                continue
            lines.append(
                f'      subgraph C{branch_index}_{case_index}["{_esc(case_label(case))}"]'
            )
            for aid in case_ids:
                if aid in branch_group_ids:
                    continue
                branch_group_ids.add(aid)
                lines.append(f'        {aid}["{_esc(labels[aid])}"]')
            lines.append("      end")
        lines.append("    end")
    for i, agent in enumerate(agents):
        aid = f"A{i}"
        steps = list(agent.steps or ())
        if aid not in branch_group_ids:
            lines.append(f'        {aid}["{_esc(labels[aid])}"]')

        consumes: list[Consume] = list(getattr(agent, "consumes", None) or ())
        if not consumes:
            for step in steps:
                specs: list[Consume] = list(step.wake_specs() or ())
                consumes.extend(consume for consume in specs if consume.wakes)
        seen_types: set[str] = set()
        for consume in consumes:
            tname = getattr(consume, "artifact_type", None)
            if tname is None or tname.__name__ in seen_types:
                continue
            seen_types.add(tname.__name__)
            node = _artifact_node(lines, node_ids, tname.__name__)
            key = ("consume", node, aid)
            if key in seen:
                continue
            seen.add(key)
            lines.append(f"        {node} -.->|Consume| {aid}")

        for step in steps:
            ptypes = getattr(step, "produces", None) or ()
            if not ptypes:
                single = getattr(step, "artifact_type", None)
                ptypes = (single,) if single is not None else ()
            machine = hasattr(step, "next_status") and hasattr(step, "status_field")
            for ptype in ptypes:
                if ptype is None:
                    continue
                node = _artifact_node(
                    lines, node_ids, getattr(ptype, "__name__", type(ptype).__name__)
                )
                action = "lifecycle" if machine else "creates"
                key = ("produce", aid, node)
                if key in seen:
                    continue
                seen.add(key)
                lines.append(f"        {aid} ==>|{action}| {node}")

    lines.append("    end")
    return "\n".join(lines)


def context_to_mermaid(
    context: Context,
    *,
    relate: bool = True,
    limit: int | None = None,
) -> str:
    """Live provenance graph of a context: artifacts grouped by type + relations.

    The "graph" here is the *state* — artifacts and `patch.link` relations, not
    orchestration (§72). With `limit` only the first N artifacts (in store order)
    are shown and relations are restricted to them.
    """
    artifacts = context.list_artifacts()
    if limit is not None and limit > 0:
        artifacts = artifacts[:limit]

    type_ids: dict[str, str] = {}
    node_ids: dict[str, str] = {}
    for i, artifact in enumerate(artifacts):
        tname = artifact.data.__class__.__name__
        type_ids.setdefault(tname, f"T{len(type_ids)}")
        node_ids[artifact.id] = f"N{i}"

    lines: list[str] = ["flowchart TD"]
    by_type: dict[str, list[str]] = {}
    for artifact in artifacts:
        by_type.setdefault(artifact.data.__class__.__name__, []).append(artifact.id)
    for tname, tid in type_ids.items():
        lines.append(f'    subgraph {tid}["{_esc(tname)}"]')
        for mid in by_type[tname]:
            lines.append(f'        {node_ids[mid]}["{_esc(tname)}:{_esc(mid)}"]')
        lines.append("    end")

    if relate:
        for rel in context.relations():
            if rel.source_id not in node_ids or rel.target_id not in node_ids:
                continue
            lines.append(
                f'    {node_ids[rel.source_id]} -->|"{_esc(rel.relation)}"| '
                f"{node_ids[rel.target_id]}"
            )
    return "\n".join(lines)


def trace_to_mermaid(trace: RunTrace) -> str:
    """sequenceDiagram of one run: agent spans over time, writes, LLM calls."""
    lines: list[str] = ["sequenceDiagram"]
    lines.append("    participant RT as Runtime")
    pid_of: dict[str, str] = {"__runtime__": "RT"}
    has_llm = any(span.llm_calls for span in trace.spans)
    for span in trace.spans:
        if span.agent not in pid_of:
            pid = f"A{len(pid_of)}"
            pid_of[span.agent] = pid
            lines.append(f'    participant {pid} as "{_esc(span.agent)}"')
    if has_llm:
        lines.append('    participant LL as "LLM (recording)"')

    for span in trace.spans:
        pid = pid_of[span.agent]
        event = _esc(span.event_type) if span.event_type else "react"
        if span.event_artifact_type:
            event += f" · {_esc(span.event_artifact_type)}"
        lines.append(f"    RT->>{pid}: {event}")
        lines.append(f"    activate {pid}")
        for call in span.llm_calls:
            model = call.model or call.provider or "llm"
            stat = (
                f"{call.prompt_tokens} in → {call.completion_tokens} out · "
                f"{call.latency_ms:.0f} ms"
            )
            span_msg = f"{_esc(model)} · {stat}"
            if call.error:
                span_msg += f" · ⚠ {_esc(call.error)}"
            lines.append(f"    {pid}->>LL: {span_msg}")
        for tool in span.tools:
            msg = f"{tool.tool} · {tool.latency_ms:.0f} ms"
            if not tool.ok:
                msg += f" · ⚠ {_esc(tool.error or 'failed')}"
            lines.append(f"    {pid}->>{pid}: tool {_esc(msg)}")
        result = [
            _plural(len(span.writes), "write"),
            _plural(len(span.reads), "read"),
            f"{span.latency_ms:.0f} ms",
        ]
        if span.error:
            result.append(f"⚠ {_esc(span.error)}")
        lines.append(f"    {pid}-->>RT: {' · '.join(result)}")
        lines.append(f"    deactivate {pid}")

    outcome = trace.outcome or "?"
    lines.append(
        f"    Note over RT: outcome={_esc(outcome)} · "
        f"duration={trace.duration_ms:.0f} ms"
    )
    return "\n".join(lines)


def trace_provenance_to_mermaid(
    trace: RunTrace,
    *,
    max_nodes: int | None = None,
    max_edges: int | None = None,
    include_internal: bool = False,
) -> str:
    """Mermaid provenance graph of one run: written artifacts + `patch.link` edges (§34).

    Artifacts written by any span become nodes; the `relations` recorded by the
    spans become the edges — a per-run "evidence graph" (`Answer →supported_by→
    Claim →derived_from→ Evidence →extracted_from→ Doc`).

    `max_nodes`/`max_edges` cap the graph for the dashboard; use
    `trace_provenance_graph` when the caller also needs the truncation flag.
    """
    source, _ = trace_provenance_graph(
        trace,
        max_nodes=max_nodes,
        max_edges=max_edges,
        include_internal=include_internal,
    )
    return source


def trace_provenance_graph(
    trace: RunTrace,
    *,
    max_nodes: int | None = None,
    max_edges: int | None = None,
    clickable: bool = False,
    include_internal: bool = False,
) -> tuple[str, bool]:
    """The provenance Mermaid source plus whether nodes/edges were capped.

    Internal `Deletion` audit markers are hidden by default so evidence graphs
    show the domain artifacts and their provenance rather than the bookkeeping
    created by cleanup nodes. Deleted domain artifacts stay in the graph with
    a dashed style.
    """

    def _short(data_type: str) -> str:
        return data_type.rsplit(".", 1)[-1] if data_type else "artifact"

    def _is_internal(data_type: str) -> bool:
        return _short(data_type) == "Deletion"

    def _short_id(value: str) -> str:
        # Keep a qualifier (`final:<uuid>`, `turn:<uuid>`) so two artifacts that
        # share a UUID tail do not collapse into the same label.
        head, sep, tail = value.rpartition(":")
        if sep:
            return f"{head}:{tail[-8:]}" if len(tail) > 8 else value
        return value if len(value) <= 12 else "…" + value[-8:]

    selected: dict[str, tuple[str, str]] = {}
    deleted: set[str] = set()
    truncated = False

    def add_node(artifact_id: str, data_type: str) -> None:
        nonlocal truncated
        if not include_internal and (
            _is_internal(data_type) or artifact_id.startswith("deleted:")
        ):
            return
        current = selected.get(artifact_id)
        if current is not None:
            # A relation may reach a node before its typed write does; upgrade
            # the placeholder instead of keeping "artifact".
            if data_type and (not current[0] or current[0] == "artifact"):
                selected[artifact_id] = (data_type, artifact_id)
            return
        if max_nodes is not None and len(selected) >= max_nodes:
            truncated = True
            return
        selected[artifact_id] = (data_type, artifact_id)

    for span in trace.spans:
        for write in span.writes:
            add_node(write.artifact_id, _short(write.data_type))
            if write.op_type == "delete":
                deleted.add(write.artifact_id)
        for rel in span.relations:
            add_node(rel.source_id, rel.source_type or "artifact")
            add_node(rel.target_id, rel.target_type or "artifact")
    if not selected:
        return 'flowchart TD\n    EMPTY["no provenance recorded"]', truncated

    lines: list[str] = ["flowchart TD"]
    node_ids: dict[str, str] = {}
    for index, (artifact_id, (tname, _)) in enumerate(selected.items()):
        node = f"N{index}"
        node_ids[artifact_id] = node
        label = f"{tname}:{_short_id(artifact_id)}"
        if artifact_id in deleted:
            label = f"deleted {label}"
        lines.append(f'    {node}["{_esc(label)}"]')
        if clickable:
            lines.append(
                f'    click {node} href "#artifact-{quote(artifact_id, safe="")}"'
            )
    edges = 0
    for span in trace.spans:
        for rel in span.relations:
            if rel.source_id not in node_ids or rel.target_id not in node_ids:
                continue
            if max_edges is not None and edges >= max_edges:
                truncated = True
                break
            lines.append(
                f'    {node_ids[rel.source_id]} -->|"{_esc(rel.relation)}"| '
                f"{node_ids[rel.target_id]}"
            )
            edges += 1
        if max_edges is not None and edges >= max_edges:
            break
    if deleted:
        lines.append("    classDef deleted stroke-dasharray: 4 2,color:#8b949e")
        ids = ",".join(
            node_ids[artifact_id] for artifact_id in selected if artifact_id in deleted
        )
        if ids:
            lines.append(f"    class {ids} deleted")
    return "\n".join(lines), truncated


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("s" if n != 1 else "")


__all__ = [
    "blueprint",
    "context_to_mermaid",
    "trace_provenance_graph",
    "trace_provenance_to_mermaid",
    "trace_to_mermaid",
]
