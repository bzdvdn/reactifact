"""Markdown rendering for typed Flow contracts."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from ..expectations.stages import stage_ack_review_view
from ..expectations.waivers import waiver_renewal_statuses
from .models import AgentContract, ConsumeContract, ContractReport, StepContract
from .ports import _endpoint_names, _port_label, _report_stages


def _join_consumes(consumes: Sequence[ConsumeContract]) -> str:
    parts: list[str] = []
    for consume in consumes:
        label = consume.artifact
        if consume.events:
            label += "." + "|".join(consume.events)
        suffix = "" if consume.wakes else " (read-only)"
        if consume.condition:
            suffix += f" when {consume.condition}"
        parts.append(f"`{label}`{suffix}")
    return ", ".join(parts)


def _markdown_group(lines: list[str], group: AgentContract, *, heading: int) -> None:
    h = "#" * heading
    single = len(group.steps) == 1 and group.steps[0].name == group.name
    if single:
        lines.extend([f"{h} `{group.name}`", ""])
        if group.stage:
            lines.append(f"- stage: `{group.stage}`")
        _markdown_step(lines, group.steps[0], step_heading=None)
        lines.append("")
        return
    lines.extend([f"{h} `{group.name}` ({group.kind})", ""])
    if group.stage:
        lines.append(f"- stage: `{group.stage}`")
    if group.consumes:
        lines.append(f"- consumes: {_join_consumes(group.consumes)}")
    lines.append("")
    for step in group.steps:
        _markdown_step(lines, step, step_heading=heading + 1)
    lines.append("")


def _markdown_step(
    lines: list[str], step: StepContract, *, step_heading: int | None
) -> None:
    if step_heading is not None:
        lines.extend([f"{'#' * step_heading} `{step.name}` ({step.kind})", ""])
    if step.inputs:
        lines.append(
            "- inputs: "
            + ", ".join(
                f"`{_port_label(port, input_port=True)}`" for port in step.inputs
            )
        )
    if step.outputs:
        lines.append(
            "- outputs: "
            + ", ".join(
                f"`{_port_label(port, input_port=False)}`" for port in step.outputs
            )
        )
    if step.on:
        lines.append(f"- on: {_join_consumes(step.on)}")
    if step.consumes:
        lines.append(f"- consumes: {_join_consumes(step.consumes)}")
    if step.produces:
        lines.append("- produces: " + ", ".join(f"`{name}`" for name in step.produces))
    if step.deletes:
        lines.append("- deletes: " + ", ".join(f"`{name}`" for name in step.deletes))
    if step.tools:
        lines.append("- tools:")
        for tool in step.tools:
            flags = " (destructive)" if tool.destructive else ""
            desc = f" — {tool.description}" if tool.description else ""
            lines.append(f"  - `{tool.name}`{flags}{desc}")
    if step.timeout is not None:
        lines.append(f"- timeout: {step.timeout:g}s")
    if step.retry is not None:
        lines.append("- retry: " + ", ".join(f"{k}={v}" for k, v in step.retry.items()))
    if step_heading is not None:
        lines.append("")


def _markdown_review_banner(review: dict[str, Any]) -> list[str]:
    view = review["review_view"]
    if not view.get("historical"):
        return []
    seconds = view.get("review_within_seconds")
    window = f", review_within `{seconds}s`" if seconds else ""
    return [
        f"> **Historical as-of view.** `as_of` `{view.get('as_of', '')}` · "
        f"`generated_at` `{view.get('generated_at', '')}` · "
        f"`clock` `{view.get('clock', '')}`{window}. Not live state.",
        "",
    ]


def report_to_markdown(
    report: ContractReport,
    *,
    as_of: datetime | None = None,
    review_within: timedelta | int | float | None = None,
    generated_at: datetime | None = None,
) -> str:
    review = stage_ack_review_view(
        report.expectation_stage_acks,
        as_of=as_of,
        generated_at=generated_at,
        review_within=review_within,
    )
    lines = ["# reactifact contracts", "", *_markdown_review_banner(review)]
    stages = _report_stages(report)
    seed_names = _endpoint_names(report, seed=True)
    answer_names = _endpoint_names(report, seed=False)
    if seed_names or answer_names or stages:
        lines.append("## Flow")
        lines.append("")
        if seed_names:
            lines.append("- seed: " + ", ".join(f"`{name}`" for name in seed_names))
        if answer_names:
            lines.append("- answer: " + ", ".join(f"`{name}`" for name in answer_names))
        if stages:
            lines.append(
                "- stages: " + " → ".join(f"`{stage.name}`" for stage in stages)
            )
        lines.append("")
    if report.wiring is not None:
        lines.extend(["## Wiring", "", report.wiring.to_markdown(heading=3), ""])
    if report.branches:
        lines.extend(["## Branches", ""])
        for branch in report.branches:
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
    if report.expectations:
        lines.extend(["## Expectations", ""])
        if report.expectation_manifest_sha256:
            lines.append(f"- manifest: `{report.expectation_manifest_sha256}`")
        if report.waiver_policy is not None:
            lines.append(
                "- waiver policy: "
                f"max_self_renewals={report.waiver_policy.max_self_renewals}, "
                "require_distinct_after="
                + (
                    str(report.waiver_policy.require_distinct_after)
                    if report.waiver_policy.require_distinct_after is not None
                    else "none"
                )
            )
        for item in report.expectations:
            kind = item.kind
            if item.aggregate:
                kind = f"aggregate:{item.aggregate}"
            status = f"effective `{item.effective_severity}`" + (
                " (promoted)" if item.promoted else ""
            )
            if item.warn_until:
                status += f", warn_until `{item.warn_until}`"
            if item.owner:
                status += f", owner `{item.owner}`"
            if item.acknowledged:
                status += ", promotion acknowledged"
            type_label = f"`{item.artifact_type or 'any'}`"
            if item.artifact_type_id and item.artifact_type_id != item.artifact_type:
                type_label += f" (`{item.artifact_type_id}`)"
            lines.append(f"- `{item.id}` ({kind}, {type_label}): {status}")
        lines.append("")
    if report.expectation_stage_acks:
        ack_summary = review["summary"]
        soon = review.get("expiring_soon")
        soon_text = (
            f", {soon['count']} expiring soon by {soon['expires_before']}"
            if soon is not None
            else ""
        )
        expiring_ids = set((soon or {}).get("ack_ids", []))
        lines.extend(
            [
                "## Expectation stage acknowledgments",
                "",
                f"{ack_summary['total']} recorded: {ack_summary['active']} active "
                f"({ack_summary['indefinite']} indefinite, "
                f"{ack_summary['active_expiring']} expiring), "
                f"{ack_summary['expired']} expired{soon_text}.",
                "",
            ]
        )
        for ack in report.expectation_stage_acks:
            expiry = (
                "indefinite"
                if ack.indefinite
                else (
                    ack.expires_at.isoformat()
                    if ack.expires_at is not None
                    else "unknown"
                )
            )
            soon_badge = ", expiring soon" if ack.id in expiring_ids else ""
            lines.append(
                f"- `{ack.id}`: expectation `{ack.expectation_id}` "
                f"(config `{ack.config_sha256[:12]}`), actor: {ack.actor}, "
                f"expires: {expiry}, reason: {ack.reason}{soon_badge}"
            )
        lines.append("")
    if report.expectation_waivers:
        lines.extend(["## Expectation waivers", ""])
        statuses = {
            status.waiver_id: status
            for status in waiver_renewal_statuses(
                report.expectation_waivers, report.waiver_policy
            )
        }
        for waiver in report.expectation_waivers:
            expiry = (
                "indefinite"
                if waiver.indefinite
                else (
                    waiver.expires_at.isoformat()
                    if waiver.expires_at is not None
                    else "unknown"
                )
            )
            renewal_status = statuses[waiver.id]
            renewal = (
                f", self-renewals: {renewal_status.self_renewal_streak}"
                + (" (repeated)" if renewal_status.repeated else "")
                + (
                    ", distinct approver required"
                    if renewal_status.requires_distinct_approver
                    else ""
                )
            )
            lines.append(
                f"- `{waiver.id}`: expectation `{waiver.expectation_id}` for "
                f"consumer `{waiver.consumer}` — {waiver.reason} "
                f"(actor: {waiver.actor}, expires: {expiry}{renewal})"
            )
        lines.append("")
    if not report.agents:
        lines.append("_No nodes._")
        return "\n".join(lines) + "\n"
    staged = {stage.name: stage for stage in stages}
    emitted: set[str] = set()
    if staged:
        for stage in stages:
            members = [g for g in report.agents if g.stage == stage.name]
            if not members:
                continue
            emitted.update(g.name for g in members)
            lines.extend([f"## Stage `{stage.name}`", ""])
            meta = [f"- wake: `{stage.wake}`", f"- reopen: `{stage.reopen}`"]
            meta.append("- nodes: " + ", ".join(f"`{g.name}`" for g in members))
            lines.extend(meta)
            lines.append("")
            for group in members:
                _markdown_group(lines, group, heading=3)
        remainder = [g for g in report.agents if g.name not in emitted]
        for group in remainder:
            _markdown_group(lines, group, heading=2)
    else:
        for group in report.agents:
            _markdown_group(lines, group, heading=2)
    return "\n".join(lines).rstrip() + "\n"


__all__ = ["report_to_markdown"]
