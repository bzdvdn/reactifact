"""Human-readable wiring views: steps and the artifact types they connect.

`ContractReport` is the structured/JSON contract. This module is its
reading-oriented sibling: one compact row per step (`wake`, `gate`, `reads`,
`produces`, `deletes`, `scope`) and one row per artifact (`seed`/`internal`/
`terminal`, who produces and consumes it). Nothing here changes the runtime or
the authoring surface; both views are derived from `Group`/`Step` declarations.
"""

from __future__ import annotations

import html as _html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..consume import Consume
from ..group import Group
from ..selector import describe_condition
from ..step import Step
from ..step.select import SelectSpec


def _type_name(value: Any) -> str:
    return getattr(value, "__name__", str(value))


def _format_scope(scope: Any) -> str:
    if scope is None:
        return ""
    if isinstance(scope, str):
        return scope
    return getattr(scope, "field", "") or str(scope)


def _format_select(spec: SelectSpec) -> str:
    text = spec.artifact
    if spec.collection:
        text += "[]"
    elif not spec.required:
        text += "?"
    if spec.condition:
        text += f"({spec.condition})"
    if spec.read_only:
        text += " (read)"
    if spec.events and set(spec.events) != {
        "artifact_created",
        "artifact_updated",
    }:
        text += f" [{', '.join(spec.events)}]"
    if spec.debounce:
        text += " [debounce]"
    return text


def _format_consume(consume: Consume) -> str:
    text = _type_name(consume.artifact_type)
    if consume.condition is not None:
        condition = describe_condition(consume.condition)
        # A branch case compiles to an internal `matches` closure; it is the
        # branch's business, not a readable step condition.
        if condition and condition != "matches":
            text += f"({condition})"
    if not consume.wakes:
        text += " (read)"
    if consume.include_subclasses:
        text += " [subclasses]"
    if consume.debounce:
        text += " [debounce]"
    return text


def _wake_types(group: Group) -> tuple[str, ...]:
    names: list[str] = []
    if group.consumes:
        for consume in group.consumes:
            if consume.artifact_type is not None:
                names.append(_type_name(consume.artifact_type))
    else:
        for trigger in group.triggers:
            if trigger.artifact_type is not None:
                names.append(_type_name(trigger.artifact_type))
    return tuple(dict.fromkeys(names))


def _format_wake(group: Group) -> tuple[str, ...]:
    if group.consumes:
        return tuple(_format_consume(consume) for consume in group.consumes)
    return _wake_types(group)


def _format_gate(step: Step) -> tuple[str, ...]:
    override = getattr(step, "_gate_override", None)
    if override is not None:
        return tuple(_format_consume(consume) for consume in override)
    if getattr(step, "_explicit_inputs", False):
        return tuple(_format_consume(consume) for consume in step.gate_specs() or ())
    return ()


def _step_kind(step: Step) -> str:
    return (
        "function" if getattr(step, "_func", None) is not None else type(step).__name__
    )


def _step_label(item: StepWiring) -> str:
    suffix = f" ({item.kind})" if item.kind == "function" else ""
    return f"{item.step}{suffix}"


def _issue_marker(issues: Sequence[str]) -> str:
    if any(line.startswith("!!") for line in issues):
        return "!!"
    if issues:
        return "~"
    return ""


def _issue_line(issue: Any) -> str:
    marker = "!!" if getattr(issue, "severity", "") == "error" else "~"
    return f"{marker} {getattr(issue, 'code', '')}: {getattr(issue, 'message', '')}"


@dataclass(frozen=True)
class StepWiring:
    """One step's place in the wiring: what wakes it, reads and produces."""

    group: str
    step: str
    kind: str
    wake: tuple[str, ...] = ()
    gate: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    deletes: tuple[str, ...] = ()
    scope: str = ""
    branch: str = ""
    case: str = ""
    issues: tuple[str, ...] = ()
    #: Base type names (no conditions/markers) for machine-readable views.
    wake_types: tuple[str, ...] = ()
    read_types: tuple[str, ...] = ()

    @property
    def signature(self) -> str:
        """`step: reads -> produces`, the compact one-line form."""
        reads = ", ".join(self.reads) or "—"
        produces = ", ".join(self.produces) or "—"
        return f"{self.step}: {reads} -> {produces}"

    def to_text(self) -> str:
        """The expanded card used by `WiringReport.why(...)`."""
        label = f"{self.step} (function)" if self.kind == "function" else self.step
        lines = [label]
        if self.group != self.step:
            lines[0] += f"  group={self.group}"
        if self.scope:
            lines[0] += f"  scope={self.scope}"
        if self.branch:
            label = self.branch
            if self.case:
                label += f"[{self.case}]"
            lines.append(f"  branch:   {label}")
        lines.extend(
            [
                f"  wake:     {_join(self.wake)}",
                f"  gate:     {_join(self.gate)}",
                f"  reads:    {_join(self.reads)}",
                f"  produces: {_join(self.produces)}",
                f"  deletes:  {_join(self.deletes)}",
            ]
        )
        for issue in self.issues:
            lines.append(f"  {issue}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ArtifactWiring:
    """One artifact type and the steps that produce/consume it."""

    name: str
    produced_by: tuple[str, ...] = ()
    consumed_by: tuple[str, ...] = ()
    required_by: tuple[str, ...] = ()
    seed: bool = False
    terminal: bool = False
    issues: tuple[str, ...] = ()

    @property
    def kind(self) -> str:
        if self.seed and self.terminal:
            return "seed/terminal"
        if self.seed:
            return "seed"
        if self.terminal:
            return "terminal"
        return "internal"

    def to_text(self) -> str:
        lines = [
            f"{self.name}  {self.kind}",
            f"  produced by:  {_join(self.produced_by)}",
            f"  consumed by:  {_join(self.consumed_by)}",
            f"  required by:  {_join(self.required_by)}",
        ]
        if self.issues:
            lines.append("  issues:")
            lines.extend(f"    {issue}" for issue in self.issues)
        return "\n".join(lines)


@dataclass(frozen=True)
class WiringReport:
    """The static reading view of a pipeline: steps plus artifact inventory."""

    steps: tuple[StepWiring, ...] = ()
    artifacts: tuple[ArtifactWiring, ...] = ()
    issues: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": [
                {
                    "group": item.group,
                    "step": item.step,
                    "kind": item.kind,
                    "wake": list(item.wake),
                    "gate": list(item.gate),
                    "reads": list(item.reads),
                    "produces": list(item.produces),
                    "deletes": list(item.deletes),
                    "scope": item.scope,
                    "branch": item.branch,
                    "case": item.case,
                    "issues": list(item.issues),
                    "wake_types": list(item.wake_types),
                    "read_types": list(item.read_types),
                }
                for item in self.steps
            ],
            "artifacts": [
                {
                    "name": item.name,
                    "kind": item.kind,
                    "produced_by": list(item.produced_by),
                    "consumed_by": list(item.consumed_by),
                    "required_by": list(item.required_by),
                    "issues": list(item.issues),
                }
                for item in self.artifacts
            ],
            "issues": list(self.issues),
        }

    def artifact(self, name: str) -> ArtifactWiring:
        """Look up one artifact type by name."""
        for item in self.artifacts:
            if item.name == name:
                return item
        available = ", ".join(item.name for item in self.artifacts)
        raise KeyError(f"{name!r} is not in this wiring; artifacts: {available}")

    def why(self, step: str) -> str:
        """The expanded card for one step (or group name)."""
        for item in self.steps:
            if item.step == step or item.group == step:
                return item.to_text()
        available = ", ".join(item.step for item in self.steps)
        raise KeyError(f"{step!r} is not in this wiring; steps: {available}")

    def to_mermaid(self) -> str:
        """An artifact-first flow: wake type -> produced type, labeled by step."""
        lines = ["flowchart LR"]
        nodes: list[str] = []
        for artifact in self.artifacts:
            node = _node_id(artifact.name)
            if node not in nodes:
                nodes.append(node)
                lines.append(f'  {node}["{artifact.name}"]')
        edges: list[tuple[str, str, str]] = []
        for item in self.steps:
            for source in item.wake_types:
                for target in item.produces:
                    edge = (source, target, item.step)
                    if edge not in edges:
                        edges.append(edge)
        for source, target, label in edges:
            lines.append(f"  {_node_id(source)} -->|{label}| {_node_id(target)}")
        return "\n".join(lines)

    def to_text(self) -> str:
        """A fixed-width table, for a terminal or a PR description."""
        step_rows = [
            [
                step_item.group,
                f"{_issue_marker(step_item.issues)} {_step_label(step_item)}".strip(),
                _join(step_item.wake),
                _join(step_item.gate),
                _join(step_item.reads),
                _join(step_item.produces),
                _join(step_item.deletes),
                step_item.scope or "—",
            ]
            for step_item in self.steps
        ]
        artifact_rows = [
            [
                artifact_item.kind,
                f"{_issue_marker(artifact_item.issues)} {artifact_item.name}".strip(),
                _join(artifact_item.produced_by),
                _join(artifact_item.consumed_by),
            ]
            for artifact_item in self.artifacts
        ]
        lines = [
            "Steps",
            _table(
                [
                    "group",
                    "step",
                    "wake",
                    "gate",
                    "reads",
                    "produces",
                    "deletes",
                    "scope",
                ],
                step_rows,
            ),
        ]
        lines.append("")
        lines.append("Artifacts")
        lines.append(
            _table(["kind", "artifact", "produced_by", "consumed_by"], artifact_rows)
        )
        if self.issues:
            lines.append("")
            lines.append("Issues")
            lines.extend(f"  {issue}" for issue in self.issues)
        return "\n".join(lines)

    def to_markdown(self, *, heading: int = 2) -> str:
        h = "#" * heading
        lines = [
            f"{h} Steps",
            "",
            "| group | step | wake | gate | reads | produces | deletes | scope |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for step_item in self.steps:
            lines.append(
                f"| `{step_item.group}` | "
                f"{_issue_marker(step_item.issues)} `{_step_label(step_item)}` | "
                f"{_join(step_item.wake)} | {_join(step_item.gate)} | "
                f"{_join(step_item.reads)} | {_join(step_item.produces)} | "
                f"{_join(step_item.deletes)} | {step_item.scope or '—'} |"
            )
        lines.extend(
            [
                "",
                f"{h} Artifacts",
                "",
                "| kind | artifact | produced_by | consumed_by |",
                "| --- | --- | --- | --- |",
            ]
        )
        for artifact_item in self.artifacts:
            lines.append(
                f"| {artifact_item.kind} | "
                f"{_issue_marker(artifact_item.issues)} "
                f"`{artifact_item.name}` | "
                f"{_join(artifact_item.produced_by)} | "
                f"{_join(artifact_item.consumed_by)} |"
            )
        if self.issues:
            lines.extend(["", f"{h} Issues", ""])
            lines.extend(f"- {issue}" for issue in self.issues)
        return "\n".join(lines) + "\n"

    def to_html(self) -> str:
        """The wiring tables as HTML (used by the contracts page)."""

        def cell(value: str, cls: str = "") -> str:
            class_attr = f' class="{cls}"' if cls else ""
            return f"<td{class_attr}>{_html.escape(value or '—')}</td>"

        def marker(issues: Sequence[str]) -> str:
            if any(line.startswith("!!") for line in issues):
                return '<span class="issue">!!</span> '
            if issues:
                return '<span class="warn">~</span> '
            return ""

        step_rows = []
        for step_item in self.steps:
            tone = (
                "error"
                if any(line.startswith("!!") for line in step_item.issues)
                else ("warn" if step_item.issues else "")
            )
            step_rows.append(
                "<tr>"
                + cell(step_item.group, "mono")
                + f'<td class="mono {tone}">{marker(step_item.issues)}'
                + _html.escape(_step_label(step_item))
                + "</td>"
                + cell(", ".join(step_item.wake), "mono")
                + cell(", ".join(step_item.gate), "mono")
                + cell(", ".join(step_item.reads), "mono reads")
                + cell(", ".join(step_item.produces), "mono")
                + cell(", ".join(step_item.deletes), "mono deletes")
                + cell(step_item.scope, "mono")
                + "</tr>"
            )
        artifact_rows = []
        for artifact_item in self.artifacts:
            tone = (
                "error"
                if any(line.startswith("!!") for line in artifact_item.issues)
                else ("warn" if artifact_item.issues else "")
            )
            artifact_rows.append(
                "<tr>"
                + cell(artifact_item.kind)
                + f'<td class="mono {tone}">{marker(artifact_item.issues)}'
                + _html.escape(artifact_item.name)
                + "</td>"
                + cell(", ".join(artifact_item.produced_by), "mono")
                + cell(", ".join(artifact_item.consumed_by), "mono")
                + "</tr>"
            )
        parts = [
            '<div class="wiring-view">',
            "<h3>Steps</h3>",
            '<div class="wiring-scroll"><table class="wiring-table">',
            '<colgroup><col style="width:11%"><col style="width:14%">'
            '<col style="width:20%"><col style="width:10%">'
            '<col style="width:22%"><col style="width:10%">'
            '<col style="width:8%"><col style="width:5%"></colgroup>',
            "<thead><tr><th>group</th><th>step</th><th>wake</th><th>gate</th>"
            "<th>reads</th><th>produces</th><th>deletes</th><th>scope</th>"
            "</tr></thead><tbody>",
            *step_rows,
            "</tbody></table></div>",
            "<h3>Artifacts</h3>",
            '<div class="wiring-scroll"><table class="wiring-table">',
            '<colgroup><col style="width:10%"><col style="width:20%">'
            '<col style="width:35%"><col style="width:35%"></colgroup>',
            "<thead><tr><th>kind</th><th>artifact</th><th>produced_by</th>"
            "<th>consumed_by</th></tr></thead><tbody>",
            *artifact_rows,
            "</tbody></table></div>",
        ]
        if self.issues:
            parts.append("<h3>Issues</h3>")
            parts.append('<ul class="wiring-issues">')
            parts.extend(f"<li>{_html.escape(issue)}</li>" for issue in self.issues)
            parts.append("</ul>")
        parts.append("</div>")
        return "\n".join(parts)


def _join(values: Iterable[str]) -> str:
    return ", ".join(values) if values else "—"


def _node_id(name: str) -> str:
    return re.sub(r"\W", "_", name) or "artifact"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def format_row(row: Sequence[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row))

    lines = [format_row(headers), "  ".join("-" * width for width in widths)]
    lines.extend(format_row(row) for row in rows)
    return "\n".join(lines)


def build_wiring(
    groups: Iterable[Group],
    *,
    seeds: Iterable[type | str] = (),
    terminal: Iterable[type | str] = (),
    infer_roles: bool = False,
    validation: Any | None = None,
) -> WiringReport:
    """Derive the step/artifact reading view from wired groups.

    `seeds`/`terminal` come from the pipeline definition. With
    `infer_roles=True` (the CLI path, where only groups are loaded), a type
    consumed but never produced is a seed, and a type produced but never
    consumed is terminal. `validation` (a `ValidationReport`) marks rows and
    the artifact inventory with `!!`/`~` issues.
    """
    group_list = list(groups)
    seed_names = [_type_name(item) for item in seeds]
    terminal_names = [_type_name(item) for item in terminal]
    steps: list[StepWiring] = []
    produced_by: dict[str, list[str]] = {}
    consumed_by: dict[str, list[str]] = {}
    required_by: dict[str, list[str]] = {}
    step_issues: dict[tuple[str, str], list[str]] = {}
    group_issues: dict[str, list[str]] = {}
    artifact_issues: dict[str, list[str]] = {}
    all_issues: list[str] = []
    order: list[str] = []

    if validation is not None:
        for issue in getattr(validation, "issues", ()):
            line = _issue_line(issue)
            all_issues.append(line)
            code = getattr(issue, "code", "")
            agents = tuple(getattr(issue, "agents", ()) or ())
            artifact = getattr(issue, "artifact", "")
            if code in {"step_unreachable", "step_gate_not_in_on"} and len(agents) >= 2:
                step_issues.setdefault((agents[0], agents[1]), []).append(line)
            elif artifact:
                artifact_issues.setdefault(artifact, []).append(line)
            elif len(agents) == 1:
                group_issues.setdefault(agents[0], []).append(line)

    def remember(name: str) -> None:
        if name not in order:
            order.append(name)

    for group in group_list:
        wake = _format_wake(group)
        wake_types = _wake_types(group)
        branch = getattr(group, "_branch_name", "")
        case = getattr(group, "_branch_case", "")
        branch_on = getattr(group, "_branch_on", None)
        branch_type = _type_name(branch_on) if branch_on is not None else ""
        if branch and branch_type:
            wake = tuple(
                f"{item}[case={case}]"
                if item == branch_type or item.startswith(f"{branch_type}(")
                else item
                for item in wake
            )
        for consume in group.consumes:
            if consume.artifact_type is not None:
                name = _type_name(consume.artifact_type)
                remember(name)
                _append(consumed_by, name, group.name)
                if getattr(consume, "required", True) and not getattr(
                    consume, "collection", False
                ):
                    _append(required_by, name, group.name)
        for step in group.steps or ():
            reads = tuple(_format_select(spec) for spec in step.input_specs())
            produces = tuple(_type_name(item) for item in (step.produces or ()))
            deletes = tuple(_type_name(item) for item in (step.deletes or ()))
            read_types = tuple(spec.artifact for spec in step.input_specs())
            gate = _format_gate(step)
            if branch:
                gate = tuple(item for item in gate if not item.startswith(branch_type))
                gate = (f"branch:{case}", *gate)
            issues = tuple(
                [
                    *group_issues.get(group.name, []),
                    *step_issues.get((group.name, step.name), []),
                ]
            )
            steps.append(
                StepWiring(
                    group=group.name,
                    step=step.name,
                    kind=_step_kind(step),
                    wake=wake,
                    gate=gate,
                    reads=reads,
                    produces=produces,
                    deletes=deletes,
                    scope=_format_scope(step.scope),
                    branch=branch,
                    case=case,
                    issues=issues,
                    wake_types=wake_types,
                    read_types=read_types,
                )
            )
            for spec in step.input_specs():
                remember(spec.artifact)
                _append(consumed_by, spec.artifact, group.name)
                if spec.required and not spec.collection:
                    _append(required_by, spec.artifact, group.name)
            for name in produces:
                remember(name)
                _append(produced_by, name, group.name)

    for name in seed_names:
        remember(name)
    for name in terminal_names:
        remember(name)

    if infer_roles and not seed_names and not terminal_names:
        seed_names = [name for name in order if not produced_by.get(name)]
        terminal_names = [name for name in order if not consumed_by.get(name)]

    seed_set = set(seed_names)
    terminal_set = set(terminal_names)
    artifacts = tuple(
        ArtifactWiring(
            name=name,
            produced_by=tuple(produced_by.get(name, ())),
            consumed_by=tuple(consumed_by.get(name, ())),
            required_by=tuple(required_by.get(name, ())),
            seed=name in seed_set,
            terminal=name in terminal_set,
            issues=tuple(artifact_issues.get(name, ())),
        )
        for name in order
    )
    return WiringReport(
        steps=tuple(steps),
        artifacts=artifacts,
        issues=tuple(all_issues),
    )


def _append(index: dict[str, list[str]], key: str, value: str) -> None:
    values = index.setdefault(key, [])
    if value not in values:
        values.append(value)


__all__ = [
    "ArtifactWiring",
    "StepWiring",
    "WiringReport",
    "build_wiring",
]
