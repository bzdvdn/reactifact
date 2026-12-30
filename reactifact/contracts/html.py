"""Self-contained HTML rendering for the contracts page."""

from __future__ import annotations

import base64
import html as _html
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..expectations.stages import stage_ack_review_view
from ..expectations.waivers import waiver_renewal_statuses
from .models import (
    AgentContract,
    ContractReport,
    ExpectationContract,
    StageContract,
    StepContract,
)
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


def _trace_link(name: str, traces_url: str | None) -> str:
    if not traces_url:
        return ""
    href = f"{traces_url.rstrip('/')}?agent={quote(name, safe='')}"
    return (
        f'<a class="trace-link" href="{_html.escape(href, quote=True)}" '
        'onclick="event.stopPropagation()" '
        'title="View runs for this node in traces">runs ↗</a>'
    )


def _group_html(
    group: AgentContract,
    *,
    in_stage: bool = False,
    traces_url: str | None = None,
) -> str:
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
            f"{_trace_link(group.name, traces_url)}"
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
        f"{_trace_link(group.name, traces_url)}"
        f'<span class="badge accent">{_html.escape(group.kind)}</span>'
        f"{stage_badge}"
        '<span class="spacer"></span>'
        f'<span class="count">{len(group.steps)} step(s)</span>'
        "</summary>"
        f'<div class="tree-children">{steps}</div>'
        "</details>"
    )


def _groups_tree_html(
    report: ContractReport,
    stages: Sequence[StageContract],
    *,
    traces_url: str | None = None,
) -> str:
    if not stages:
        return "".join(
            _group_html(group, traces_url=traces_url) for group in report.agents
        )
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
        children = "".join(
            _group_html(group, in_stage=True, traces_url=traces_url)
            for group in members
        )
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
        parts.append(
            "".join(_group_html(group, traces_url=traces_url) for group in unstaged)
        )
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


def _badge(label: str, tone: str = "") -> str:
    cls = f"badge {tone}".strip()
    return f'<span class="{cls}">{_html.escape(label)}</span>'


def _expectation_stage_html(item: ExpectationContract) -> str:
    parts: list[str] = []
    if item.severity != item.effective_severity or item.promoted:
        parts.append(
            f"<code>{_html.escape(item.severity)}</code> → "
            f"<code>{_html.escape(item.effective_severity)}</code>"
        )
    else:
        parts.append(f"<code>{_html.escape(item.effective_severity)}</code>")
    parts.append(
        _badge(
            "promoted" if item.promoted else item.effective_severity,
            (
                "warn"
                if item.promoted
                else ("danger" if item.effective_severity == "error" else "ok")
            ),
        )
    )
    if item.acknowledged:
        parts.append(_badge("promotion acknowledged", "ok"))
    return " ".join(parts)


def _expectation_waivers_html(
    report: ContractReport,
    expectation_id: str,
    *,
    now: datetime | None = None,
) -> str:
    statuses = {
        status.waiver_id: status
        for status in waiver_renewal_statuses(
            report.expectation_waivers, report.waiver_policy
        )
    }
    rows: list[str] = []
    for waiver in report.expectation_waivers:
        if waiver.expectation_id != expectation_id:
            continue
        status = statuses[waiver.id]
        current_status = waiver.status(now=now)
        expiry = (
            "indefinite"
            if waiver.indefinite
            else (
                waiver.expires_at.isoformat()
                if waiver.expires_at is not None
                else "unknown"
            )
        )
        badges = [
            _badge(
                current_status,
                "ok" if current_status == "active" else "warn",
            )
        ]
        if status.repeated:
            badges.append(_badge("repeated self-renewal", "warn"))
        if status.requires_distinct_approver:
            badges.append(_badge("distinct approver required", "warn"))
        if status.policy_violation:
            badges.append(_badge("policy violation", "danger"))
        if waiver.renewed_from:
            badges.append(f"renews <code>{_html.escape(waiver.renewed_from)}</code>")
        rows.append(
            '<div class="exp-person">'
            f"<code>{_html.escape(waiver.id)}</code> "
            f'<span class="muted">actor</span> '
            f"<strong>{_html.escape(waiver.actor)}</strong> "
            f'<span class="muted">expires</span> '
            f"<code>{_html.escape(expiry)}</code> "
            + " ".join(badges)
            + f'<div class="muted exp-reason">{_html.escape(waiver.reason)}</div>'
            f'<div class="muted exp-meta">consumer '
            f"<code>{_html.escape(waiver.consumer)}</code> · "
            f"self-renewals {status.self_renewal_streak}"
            + (
                f" / {status.warning_threshold}"
                if status.warning_threshold is not None
                else ""
            )
            + "</div></div>"
        )
    return "".join(rows) if rows else '<span class="muted">—</span>'


def _expectation_acks_html(
    report: ContractReport,
    expectation_id: str,
    *,
    now: datetime,
    expiring_ids: set[str],
) -> str:
    rows: list[str] = []
    for ack in report.expectation_stage_acks:
        if ack.expectation_id != expectation_id:
            continue
        expiry = (
            "indefinite"
            if ack.indefinite
            else (
                ack.expires_at.isoformat() if ack.expires_at is not None else "unknown"
            )
        )
        status = ack.status(now=now)
        badges = [_badge(status, "ok" if status == "active" else "warn")]
        if ack.id in expiring_ids:
            badges.append(_badge("expiring soon", "warn"))
        rows.append(
            '<div class="exp-person">'
            f"<code>{_html.escape(ack.id)}</code> "
            f'<span class="muted">actor</span> '
            f"<strong>{_html.escape(ack.actor)}</strong> "
            f'<span class="muted">expires</span> '
            f"<code>{_html.escape(expiry)}</code> "
            + " ".join(badges)
            + f'<div class="muted exp-reason">{_html.escape(ack.reason)}</div>'
            "</div>"
        )
    return "".join(rows) if rows else '<span class="muted">—</span>'


def _expectation_row_attrs(
    item: ExpectationContract,
    *,
    report: ContractReport,
    now: datetime,
    expiring_ids: set[str],
    waiver_statuses: dict[str, Any],
) -> str:
    severity = item.effective_severity
    rank = "2" if severity == "error" else ("1" if severity == "warning" else "0")
    row_waivers = [
        waiver
        for waiver in report.expectation_waivers
        if waiver.expectation_id == item.id
    ]
    waiver_attention = any(
        waiver.status(now=now) != "active"
        or waiver_statuses[waiver.id].policy_violation
        or waiver_statuses[waiver.id].requires_distinct_approver
        for waiver in row_waivers
    )
    expiring = any(
        ack.id in expiring_ids
        for ack in report.expectation_stage_acks
        if ack.expectation_id == item.id
    )
    attention = severity == "error" or item.promoted or waiver_attention or expiring
    search = _search_attr(
        item.id,
        item.kind,
        item.aggregate,
        item.artifact_type,
        item.artifact_type_id,
        item.owner,
        item.warn_until,
        severity,
        "attention" if attention else "",
    )
    return (
        f'data-exp-id="{_html.escape(item.id, quote=True)}" '
        f'data-exp-severity="{_html.escape(severity, quote=True)}" '
        f'data-exp-rank="{rank}" '
        f'data-exp-promoted="{1 if item.promoted else 0}" '
        f'data-exp-expiring="{1 if expiring else 0}" '
        f'data-exp-attention="{1 if attention else 0}" '
        f'data-exp-owner="{_html.escape(item.owner or "", quote=True)}" '
        f'data-exp-deadline="{_html.escape(item.warn_until or "", quote=True)}" '
        f'data-search="{search}"'
    )


def _expectations_html(report: ContractReport, review: dict[str, Any]) -> str:
    review_view = review["review_view"]
    now = datetime.fromisoformat(str(review_view["as_of"]))
    if (
        not report.expectations
        and not report.expectation_waivers
        and not report.expectation_stage_acks
    ):
        return ""
    errors = sum(
        1 for item in report.expectations if item.effective_severity == "error"
    )
    promoted = sum(1 for item in report.expectations if item.promoted)
    waivers_active = sum(
        1 for waiver in report.expectation_waivers if waiver.is_active(now=now)
    )
    waivers_expired = len(report.expectation_waivers) - waivers_active
    ack_summary = review["summary"]
    expiring_ids = set((review.get("expiring_soon") or {}).get("ack_ids", []))
    waiver_statuses = {
        status.waiver_id: status
        for status in waiver_renewal_statuses(
            report.expectation_waivers, report.waiver_policy
        )
    }
    stats = [
        f"<span><b>{len(report.expectations)}</b> expectations</span>",
        f'<span><b class="{"err" if errors else "ok"}">{errors}</b> error stage</span>',
        f'<span><b class="{"warn" if promoted else "ok"}">{promoted}</b> promoted</span>',
        f"<span><b>{waivers_active}</b> active waivers</span>",
        f"<span><b>{waivers_expired}</b> expired waivers</span>",
        f"<span><b>{ack_summary['active']}</b> active acks</span>",
        f"<span><b>{ack_summary['indefinite']}</b> indefinite acks</span>",
        f"<span><b>{ack_summary['active_expiring']}</b> expiring acks</span>",
        f"<span><b>{ack_summary['expired']}</b> expired acks</span>",
    ]
    if "expiring_soon" in review:
        stats.append(
            f"<span><b>{review['expiring_soon']['count']}</b> expiring soon</span>"
        )
    meta: list[str] = []
    if review_view.get("historical"):
        meta.append(
            '<span class="badge warn">historical as-of view</span> '
            f"as_of <code>{_html.escape(str(review_view['as_of']))}</code>"
        )
    if report.expectation_manifest_sha256:
        meta.append(
            "manifest <code>"
            + _html.escape(report.expectation_manifest_sha256)
            + "</code>"
        )
    if report.waiver_policy is not None:
        meta.append(
            "waiver policy: max_self_renewals="
            f"<code>{report.waiver_policy.max_self_renewals}</code>"
            + (
                ", require_distinct_after=<code>"
                + str(report.waiver_policy.require_distinct_after)
                + "</code>"
                if report.waiver_policy.require_distinct_after is not None
                else ", require_distinct_after=<code>none</code>"
            )
        )
    rows: list[str] = []
    seen_expectations: set[str] = set()
    for item in report.expectations:
        seen_expectations.add(item.id)
        kind = item.kind + (f":{item.aggregate}" if item.aggregate else "")
        type_label = f"<code>{_html.escape(item.artifact_type or 'any')}</code>"
        if item.artifact_type_id and item.artifact_type_id != item.artifact_type:
            type_label += f'<div class="muted"><code>{_html.escape(item.artifact_type_id)}</code></div>'
        owner = _html.escape(item.owner) if item.owner else "—"
        deadline = (
            f"<code>{_html.escape(item.warn_until)}</code>" if item.warn_until else "—"
        )
        attrs = _expectation_row_attrs(
            item,
            report=report,
            now=now,
            expiring_ids=expiring_ids,
            waiver_statuses=waiver_statuses,
        )
        rows.append(
            f"<tr {attrs}>"
            f"<td><code>{_html.escape(item.id)}</code>"
            f'<div class="muted">{_html.escape(kind)}</div></td>'
            f"<td>{type_label}</td>"
            f"<td>{_expectation_stage_html(item)}</td>"
            f'<td>{owner}<div class="muted">{deadline}</div></td>'
            f"<td>{_expectation_waivers_html(report, item.id, now=now)}</td>"
            f"<td>{_expectation_acks_html(report, item.id, now=now, expiring_ids=expiring_ids)}</td>"
            "</tr>"
        )
    orphan_waivers = [
        waiver
        for waiver in report.expectation_waivers
        if waiver.expectation_id not in seen_expectations
    ]
    for expectation_id in sorted({w.expectation_id for w in orphan_waivers}):
        orphan_search = _search_attr(expectation_id, "waiver orphan")
        rows.append(
            f'<tr data-exp-id="{_html.escape(expectation_id, quote=True)}" '
            'data-exp-severity="warning" data-exp-rank="1" '
            'data-exp-promoted="0" data-exp-expiring="0" '
            'data-exp-attention="1" data-exp-owner="" data-exp-deadline="" '
            f'data-search="{orphan_search}">'
            f"<td><code>{_html.escape(expectation_id)}</code>"
            '<div class="muted">waiver without declared expectation</div></td>'
            "<td>—</td><td>—</td><td>—</td>"
            f"<td>{_expectation_waivers_html(report, expectation_id, now=now)}</td>"
            "<td>—</td>"
            "</tr>"
        )
    if not rows:
        rows.append(
            '<tr><td colspan="6"><span class="muted">No expectations declared.</span></td></tr>'
        )
    return (
        '<section class="card" id="expectations">'
        '<div class="card-head"><h2>Expectations</h2>'
        '<span class="hint">pre-committed checks, waivers, stage promotions and acknowledgments</span>'
        "</div>"
        f'<div class="stats exp-stats">{"".join(stats)}</div>'
        + (f'<div class="exp-meta-line">{" · ".join(meta)}</div>' if meta else "")
        + '<div class="exp-toolbar" id="exp-toolbar">'
        '<div class="pills" id="exp-filters">'
        '<button class="pill active" type="button" data-exp-filter="all">all</button>'
        '<button class="pill" type="button" data-exp-filter="attention">needs attention</button>'
        '<button class="pill" type="button" data-exp-filter="errors">error stage</button>'
        '<button class="pill" type="button" data-exp-filter="promoted">promoted</button>'
        '<button class="pill" type="button" data-exp-filter="expiring">expiring soon</button>'
        "</div>"
        '<input class="exp-input" id="exp-owner" placeholder="owner filter…"/>'
        '<select class="exp-input" id="exp-sort">'
        '<option value="severity">sort: severity</option>'
        '<option value="deadline">sort: deadline</option>'
        '<option value="owner">sort: owner</option>'
        '<option value="id">sort: id</option>'
        "</select>"
        '<span id="exp-count" class="muted"></span>'
        '<span class="spacer"></span>'
        '<span class="review-controls">'
        '<input class="exp-input" id="review-as-of" placeholder="as_of ISO"/>'
        '<input class="exp-input" id="review-within" placeholder="review 7d"/>'
        '<button class="icon-btn" id="review-apply" type="button">Apply</button>'
        '<a class="icon-btn" id="review-live" href="?">Live</a>'
        "</span>"
        "</div>"
        '<div class="wiring-view"><div class="wiring-scroll">'
        '<table class="wiring-table expectations-table"><thead><tr>'
        "<th>Expectation</th><th>Artifact type</th><th>Stage</th>"
        "<th>Owner / deadline</th><th>Waivers</th><th>Acknowledgments</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div></div></section>"
    )


def report_to_html(
    report: ContractReport,
    *,
    title: str = "reactifact contracts",
    as_of: datetime | None = None,
    review_within: timedelta | int | float | None = None,
    generated_at: datetime | None = None,
    traces_url: str | None = None,
) -> str:
    """A report-contained HTML page (no external CSS/JS, dark-mode aware)."""
    review = stage_ack_review_view(
        report.expectation_stage_acks,
        as_of=as_of,
        generated_at=generated_at,
        review_within=review_within,
    )
    stages = _report_stages(report)
    groups = _groups_tree_html(report, stages, traces_url=traces_url)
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
        (
            '<span class="badge warn">historical as-of view</span> '
            f"as_of <code>{_html.escape(str(review['review_view']['as_of']))}</code> · "
            if review["review_view"].get("historical")
            else ""
        )
        + f"<span><b>{len(report.agents)}</b> nodes</span>"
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
    expectations_html = _expectations_html(report, review)
    expectations_nav = (
        '<a class="toplink" href="#expectations">Expectations</a>'
        if expectations_html
        else ""
    )
    sources = {
        "flow": report.to_mermaid(max_nodes=160, max_edges=320, view="flow"),
        "artifacts": report.to_mermaid(max_nodes=160, max_edges=320, view="artifacts"),
    }
    return (
        template.replace("__TITLE__", _html.escape(title))
        .replace("__FAVICON__", favicon)
        .replace("__SUMMARY__", summary)
        .replace("__EXPECTATIONS_NAV__", expectations_nav)
        .replace("__OVERVIEW__", _overview_html(report, stages, errors, warnings))
        .replace("__EXPECTATIONS__", expectations_html)
        .replace("__WIRING__", wiring_html)
        .replace("__GROUPS__", groups)
        .replace(
            "__MERMAID_SOURCES__",
            json.dumps(sources, ensure_ascii=False).replace("</", "<\\/"),
        )
    )


__all__ = ["report_to_html"]
