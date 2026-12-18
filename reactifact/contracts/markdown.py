"""Markdown rendering for typed Flow contracts."""

from __future__ import annotations

from collections.abc import Sequence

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


def report_to_markdown(report: ContractReport) -> str:
    lines = ["# reactifact contracts", ""]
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
