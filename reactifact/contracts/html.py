"""Self-contained HTML rendering for the contracts page."""

from __future__ import annotations

import base64
import html as _html
import json
from collections.abc import Sequence
from pathlib import Path

from .models import AgentContract, ContractReport, StageContract, StepContract
from .ports import (
    _endpoint_names,
    _group_inputs,
    _group_outputs,
    _port_label,
    _report_stages,
    _signature_for_ports,
    _slug,
    _step_inputs,
    _step_outputs,
)


def _chips(values: Sequence[str]) -> str:
    return "".join(
        f'<span class="chip">{_html.escape(value)}</span>' for value in values
    )


def _search_attr(*parts: str) -> str:
    return _html.escape(" ".join(part for part in parts if part), quote=True)


def _io_block(label: str, values: Sequence[str]) -> str:
    if not values:
        return ""
    return (
        f'<div><div class="io-label">{_html.escape(label)}</div>'
        f'<div class="chips">{_chips(values)}</div></div>'
    )


def _group_search(group: AgentContract) -> str:
    kind = "" if group.kind.startswith("Compiled") else group.kind
    parts: list[str] = [group.name, kind, group.stage]
    ports = [*_group_inputs(group), *_group_outputs(group)]
    for port in ports:
        parts.extend(
            [
                port.artifact,
                *port.events,
                port.condition,
                "readonly" if port.read_only else "",
                "unscoped" if port.unscoped else "",
                "debounce" if port.debounce else "",
                "join" if port.join else "",
            ]
        )
    for step in group.steps:
        step_kind = "" if step.kind.startswith("Compiled") else step.kind
        parts.extend(
            [
                step.name,
                step_kind,
                *step.produces,
                *step.deletes,
                *(tool.name for tool in step.tools),
                *(tool.description for tool in step.tools),
            ]
        )
    return _search_attr(*parts)


def _step_tools_html(step: StepContract) -> str:
    if not step.tools:
        return ""
    items = []
    for tool in step.tools:
        flags = (
            '<span class="badge accent">destructive</span>' if tool.destructive else ""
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
                + _html.escape(json.dumps(tool.schema, ensure_ascii=False, indent=2))
                + "</pre></details>"
            )
        items.append(
            '<div class="tree-tool">'
            f"<code>{_html.escape(tool.name)}</code>{flags}{desc}{schema}</div>"
        )
    return (
        '<div class="tree-tools"><div class="io-label">tools</div>'
        + "".join(items)
        + "</div>"
    )


def _step_meta_html(step: StepContract) -> str:
    meta: list[str] = []
    if step.timeout is not None:
        meta.append(f"timeout {step.timeout:g}s")
    if step.priority:
        meta.append(f"priority {step.priority}")
    if step.retry is not None:
        meta.append("retry " + ", ".join(f"{k}={v}" for k, v in step.retry.items()))
    if not meta:
        return ""
    return (
        '<div class="tree-meta">'
        + "".join(f'<span class="pill">{_html.escape(item)}</span>' for item in meta)
        + "</div>"
    )


def _step_body(step: StepContract) -> str:
    inputs = list(_step_inputs(step))
    outputs = list(_step_outputs(step))
    input_labels = [_port_label(port, input_port=True) for port in inputs]
    output_labels = [_port_label(port, input_port=False) for port in outputs]
    deleted_in_outputs = {port.artifact for port in outputs if "deleted" in port.events}
    extra_deletes = [name for name in step.deletes if name not in deleted_in_outputs]
    signature = _signature_for_ports(inputs, outputs)
    io = ""
    if input_labels or output_labels or extra_deletes:
        io = (
            '<div class="tree-io">'
            + _io_block("inputs", input_labels)
            + _io_block("outputs", output_labels)
            + _io_block("deletes", extra_deletes)
            + "</div>"
        )
    return (
        f'<div class="node-sig"><code>{_html.escape(signature)}</code></div>'
        f"{_step_meta_html(step)}{io}{_step_tools_html(step)}"
    )


def _step_search_parts(step: StepContract) -> list[str]:
    step_kind = "" if step.kind.startswith("Compiled") else step.kind
    parts = [
        step.name,
        step_kind,
        *step.produces,
        *step.deletes,
        *(tool.name for tool in step.tools),
        *(tool.description for tool in step.tools),
    ]
    for port in (*_step_inputs(step), *_step_outputs(step)):
        parts.extend(
            [
                port.artifact,
                *port.events,
                port.condition,
                "readonly" if port.read_only else "",
                "unscoped" if port.unscoped else "",
                "debounce" if port.debounce else "",
            ]
        )
    return parts


def _step_html(step: StepContract, group_id: str = "group") -> str:
    step_id = f"{group_id}-step-{_slug(step.name)}"
    search = _search_attr(*_step_search_parts(step))
    return (
        f'<details class="step tree-step" id="{step_id}" open data-search="{search}">'
        '<summary class="tree-row step-row">'
        f'<span class="tree-name"><code>{_html.escape(step.name)}</code></span>'
        f'<a class="anchor" href="#{step_id}" onclick="event.stopPropagation()" '
        'title="link to step">#</a>'
        f'<span class="kind">{_html.escape(step.kind)}</span>'
        '<span class="spacer"></span>'
        + (
            f'<span class="count">{len(step.tools)} tool(s)</span>'
            if step.tools
            else ""
        )
        + "</summary>"
        f'<div class="tree-children">{_step_body(step)}</div>'
        "</details>"
    )


def _group_html(group: AgentContract, *, in_stage: bool = False) -> str:
    group_id = f"group-{_slug(group.name)}"
    single = len(group.steps) == 1 and group.steps[0].name == group.name
    stage_badge = (
        f'<span class="badge stage">stage {_html.escape(group.stage)}</span>'
        if group.stage
        else ""
    )
    if single:
        step = group.steps[0]
        tools_badge = (
            f'<span class="count">{len(step.tools)} tool(s)</span>'
            if step.tools
            else ""
        )
        search = _group_search(group)
        return (
            f'<details class="group tree-group tree-node contract-node" '
            f'id="{group_id}" open data-search="{search}">'
            '<summary class="tree-row group-row">'
            f'<span class="tree-name"><code>{_html.escape(group.name)}</code></span>'
            f'<a class="anchor" href="#{group_id}" onclick="event.stopPropagation()" '
            'title="link to node">#</a>'
            f"{stage_badge}{tools_badge}"
            '<span class="spacer"></span>'
            "</summary>"
            f'<div class="tree-children node-body tree-step">{_step_body(step)}</div>'
            "</details>"
        )
    steps = "".join(_step_html(step, group_id) for step in group.steps)
    if not steps:
        steps = '<p class="empty">No steps.</p>'
    search = _group_search(group)
    return (
        f'<details class="group tree-group contract-node" id="{group_id}" open '
        f'data-search="{search}">'
        '<summary class="tree-row group-row">'
        f'<span class="tree-name"><code>{_html.escape(group.name)}</code></span>'
        f'<a class="anchor" href="#{group_id}" onclick="event.stopPropagation()" '
        'title="link to node">#</a>'
        f'<span class="badge accent">{_html.escape(group.kind)}</span>'
        f"{stage_badge}"
        '<span class="spacer"></span>'
        f'<span class="count">{len(group.steps)} step(s)</span>'
        "</summary>"
        f'<div class="tree-children">{steps}</div>'
        "</details>"
    )


def _groups_tree_html(report: ContractReport, stages: Sequence[StageContract]) -> str:
    if not stages:
        return "".join(_group_html(group) for group in report.agents)
    by_stage: dict[str, list[AgentContract]] = {stage.name: [] for stage in stages}
    unstaged: list[AgentContract] = []
    for group in report.agents:
        if group.stage in by_stage:
            by_stage[group.stage].append(group)
        else:
            unstaged.append(group)
    parts: list[str] = []
    for index, stage in enumerate(stages):
        members = by_stage.get(stage.name, [])
        stage_id = f"stage-{_slug(stage.name)}"
        search = _search_attr(
            stage.name,
            "stage",
            stage.wake,
            "reopen" if stage.reopen else "",
            *(group.name for group in members),
        )
        children = "".join(_group_html(group, in_stage=True) for group in members)
        if not children:
            children = '<p class="empty">No nodes.</p>'
        wake = f"wake {stage.wake}"
        reopen = '<span class="pill reopen">reopen</span>' if stage.reopen else ""
        order = stage.order if stage.order is not None else index
        parts.append(
            f'<details class="tree-stage" id="{stage_id}" open '
            f'data-search="{search}">'
            '<summary class="stage-row">'
            f'<span class="stage-name">{_html.escape(stage.name)}</span>'
            f'<a class="anchor" href="#{stage_id}" onclick="event.stopPropagation()" '
            'title="link to stage">#</a>'
            f'<span class="badge stage">stage {order + 1}</span>'
            f'<span class="pill">{_html.escape(wake)}</span>'
            f"{reopen}"
            '<span class="spacer"></span>'
            f'<span class="count">{len(members)} node(s)</span>'
            "</summary>"
            f'<div class="tree-stage-children">{children}</div>'
            "</details>"
        )
    if unstaged:
        parts.append("".join(_group_html(group) for group in unstaged))
    return "".join(parts)


def _validation_stats(
    report: ContractReport,
) -> tuple[int, int, list[tuple[str, str]]]:
    if report.wiring is None:
        return 0, 0, []
    errors = 0
    warnings = 0
    entries: list[tuple[str, str]] = []
    for line in report.wiring.issues:
        if line.startswith("!!"):
            errors += 1
            body = line[2:].strip()
            entries.append(("error", body))
        elif line.startswith("~"):
            warnings += 1
            body = line[1:].strip()
            entries.append(("warning", body))
        else:
            entries.append(("warning", line.strip()))
    return errors, warnings, entries


def _validation_links(report: ContractReport) -> dict[str, str]:
    links: dict[str, str] = {}
    if report.wiring is None:
        return links
    for step in report.wiring.steps:
        for line in step.issues:
            body = (
                line[2:].strip() if line.startswith("!!") else line.lstrip("~ ").strip()
            )
            links.setdefault(body, f"#group-{_slug(step.group)}")
    for artifact in report.wiring.artifacts:
        for line in artifact.issues:
            body = (
                line[2:].strip() if line.startswith("!!") else line.lstrip("~ ").strip()
            )
            links.setdefault(body, f"#artifact-{_slug(artifact.name)}")
    return links


def _overview_html(
    report: ContractReport,
    stages: Sequence[StageContract],
    errors: int,
    warnings: int,
) -> str:
    seeds = _endpoint_names(report, seed=True)
    answers = _endpoint_names(report, seed=False)
    tools = sum(len(step.tools) for group in report.agents for step in group.steps)
    seed_html = (
        '<div class="chips">' + _chips(tuple(seeds)) + "</div>"
        if seeds
        else '<span class="muted">—</span>'
    )
    answer_html = (
        '<div class="chips">' + _chips(tuple(answers)) + "</div>"
        if answers
        else '<span class="muted">—</span>'
    )
    if stages:
        stage_chips = '<span class="stage-arrow">→</span>'.join(
            f'<a class="stage-link" href="#stage-{_slug(stage.name)}">'
            f"{_html.escape(stage.name)}</a>"
            for stage in stages
        )
    else:
        stage_chips = '<span class="muted">flat (no stages)</span>'
    _, _, entries = _validation_stats(report)
    links = _validation_links(report)
    if entries:
        tone = "error" if errors else "warn"
        items = []
        for _severity, body in entries:
            href = links.get(body)
            text = _html.escape(body)
            if href:
                items.append(f'<li><a href="{href}">{text}</a></li>')
            else:
                items.append(f"<li>{text}</li>")
        banner = (
            f'<div class="validation-banner {tone}" id="validation-banner">'
            f'<div class="validation-head"><strong>{errors} error(s)</strong>'
            f" · {warnings} warning(s)</div><ul>" + "".join(items) + "</ul></div>"
        )
    else:
        banner = (
            '<div class="validation-ok" id="validation-banner">'
            "Validation ok · 0 errors · 0 warnings</div>"
        )
    return (
        '<section class="card overview-card" id="flow-overview">'
        '<div class="card-head"><h2>Flow contract</h2>'
        '<span class="hint">endpoints, stages and validation</span></div>'
        '<div class="overview-grid">'
        f'<div class="overview-item"><div class="io-label">seed</div>{seed_html}</div>'
        f'<div class="overview-item"><div class="io-label">answer</div>'
        f"{answer_html}</div>"
        '<div class="overview-item overview-stages"><div class="io-label">stages</div>'
        f'<div class="stage-sequence">{stage_chips}</div></div>'
        '<div class="overview-item"><div class="io-label">contract</div>'
        f'<div class="overview-facts"><b>{len(report.agents)}</b> nodes · '
        f"<b>{tools}</b> tools</div></div>"
        f"</div>{banner}</section>"
    )


def report_to_html(
    report: ContractReport, *, title: str = "reactifact contracts"
) -> str:
    """A report-contained HTML page (no external CSS/JS, dark-mode aware)."""
    stages = _report_stages(report)
    groups = _groups_tree_html(report, stages)
    if not groups:
        groups = '<p class="empty">No nodes.</p>'
    template_dir = Path(__file__).resolve().parent / "templates"
    template = (template_dir / "contracts.html").read_text(encoding="utf-8")
    favicon = base64.b64encode((template_dir / "favicon.svg").read_bytes()).decode(
        "ascii"
    )
    tools = sum(len(step.tools) for group in report.agents for step in group.steps)
    errors, warnings, _ = _validation_stats(report)
    summary = (
        f"<span><b>{len(report.agents)}</b> nodes</span>"
        + (f"<span><b>{len(stages)}</b> stages</span>" if stages else "")
        + f"<span><b>{tools}</b> tools</span>"
        + (
            f'<span><b class="{"err" if errors else "ok"}">{errors}</b> errors</span>'
            if errors
            else '<span class="ok">validation ok</span>'
        )
    )
    wiring_html = (
        report.wiring.to_html()
        if report.wiring is not None
        else '<p class="empty">No wiring.</p>'
    )
    sources = {
        "flow": report.to_mermaid(max_nodes=160, max_edges=320, view="flow"),
        "artifacts": report.to_mermaid(max_nodes=160, max_edges=320, view="artifacts"),
    }
    return (
        template.replace("__TITLE__", _html.escape(title))
        .replace("__FAVICON__", favicon)
        .replace("__SUMMARY__", summary)
        .replace("__OVERVIEW__", _overview_html(report, stages, errors, warnings))
        .replace("__WIRING__", wiring_html)
        .replace("__GROUPS__", groups)
        .replace(
            "__MERMAID_SOURCES__",
            json.dumps(sources, ensure_ascii=False).replace("</", "<\\/"),
        )
    )


__all__ = ["report_to_html"]
