"""Human-readable wiring views: Flow nodes and the typed ports they use.

`ContractReport` is the structured/JSON contract. This module is its
reading-oriented sibling: one compact row per node/step (`stage`, `wake`,
`gate`, `reads`, `produces`, `deletes`, `scope`) and one row per artifact
(`seed`/`internal`/`terminal`, who produces and consumes it). Nothing here
changes the runtime or the authoring surface; both views are derived from the
compiled Flow graph.
"""

from __future__ import annotations

import html as _html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..consume import Consume
from ..flow.specs import SelectSpec
from ..selector import describe_condition

WIRING_SCHEMA_VERSION = 1


def _type_name(value: Any) -> str:
    return getattr(value, "__name__", str(value))


def _event_label(event: object) -> str:
    name = getattr(event, "name", "")
    labels = {
        "ARTIFACT_CREATED": "created",
        "ARTIFACT_UPDATED": "updated",
        "ARTIFACT_DELETED": "deleted",
        "ARTIFACT_STALE": "stale",
    }
    if name in labels:
        return labels[name]
    if isinstance(event, str):
        return event
    value = getattr(event, "value", None)
    return str(value) if value is not None else str(event)


def _consume_events(consume: Any) -> tuple[str, ...]:
    events = getattr(consume, "event_types", None) or ()
    if not events:
        return ()
    return tuple(dict.fromkeys(_event_label(event) for event in events))


def _format_scope(scope: Any) -> str:
    if scope is None:
        return ""
    if isinstance(scope, str):
        return scope
    return getattr(scope, "field", "") or str(scope)


def _format_select(spec: SelectSpec, *, wake: bool = False) -> str:
    text = spec.artifact
    if spec.collection:
        text += "[]"
    elif not spec.required and not wake:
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
    events = _consume_events(consume)
    if events:
        text += "." + "|".join(events)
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


def _wake_types(group: Any) -> tuple[str, ...]:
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


def _format_wake(group: Any) -> tuple[str, ...]:
    if group.consumes:
        return tuple(_format_consume(consume) for consume in group.consumes)
    return _wake_types(group)


def _format_gate(step: Any) -> tuple[str, ...]:
    override = getattr(step, "_gate_override", None)
    if override is not None:
        return tuple(_format_consume(consume) for consume in override)
    if getattr(step, "_explicit_inputs", False):
        return tuple(_format_consume(consume) for consume in step.gate_specs() or ())
    return ()


def _step_kind(step: Any) -> str:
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
    gate_source: str = ""
    issues: tuple[str, ...] = ()
    #: Base type names (no conditions/markers) for machine-readable views.
    wake_types: tuple[str, ...] = ()
    read_types: tuple[str, ...] = ()
    stage: str = ""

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
        if self.stage:
            lines[0] += f"  stage={self.stage}"
        if self.scope:
            lines[0] += f"  scope={self.scope}"
        if self.branch:
            label = self.branch
            if self.case:
                label += f"[{self.case}]"
            lines.append(f"  branch:   {label}")
        if self.gate_source:
            lines.append(f"  source:   {self.gate_source}")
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
class WiringChange:
    """One added/removed/changed step or artifact."""

    action: str
    target: str
    name: str
    fields: tuple[str, ...] = ()

    def to_text(self) -> str:
        marker = {"added": "+", "removed": "-", "changed": "~"}.get(self.action, "?")
        detail = f" ({', '.join(self.fields)})" if self.fields else ""
        return f"{marker} {self.target} {self.name}{detail}"


@dataclass(frozen=True)
class WiringDiff:
    """Topology changes between two `WiringReport` snapshots."""

    changes: tuple[WiringChange, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.changes

    def to_text(self) -> str:
        if not self.changes:
            return "wiring: no changes"
        return "\n".join(change.to_text() for change in self.changes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "changes": [
                {
                    "action": change.action,
                    "target": change.target,
                    "name": change.name,
                    "fields": list(change.fields),
                }
                for change in self.changes
            ]
        }


@dataclass(frozen=True)
class StepOverlay:
    """A declared step plus what the trace actually did."""

    group: str
    step: str
    ran: bool = False
    trigger: str = ""
    produced: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()

    def to_text(self) -> str:
        marker = "✓" if self.ran else "✗"
        parts = [f"{marker} {self.group}:{self.step}"]
        if self.trigger:
            parts.append(f"trigger={self.trigger}")
        if self.produced:
            parts.append(f"produced={', '.join(self.produced)}")
        if self.missing:
            parts.append(f"missing={', '.join(self.missing)}")
        if self.skipped:
            parts.append(f"skipped={'; '.join(self.skipped)}")
        return "  ".join(parts)


@dataclass(frozen=True)
class WiringOverlay:
    """Declared wiring overlaid with one `RunTrace`."""

    steps: tuple[StepOverlay, ...] = ()
    produced: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()

    def to_text(self) -> str:
        lines = ["Wiring overlay"]
        lines.extend(f"  {step.to_text()}" for step in self.steps)
        if self.produced:
            lines.append(f"  produced: {', '.join(self.produced)}")
        if self.missing:
            lines.append(f"  missing:  {', '.join(self.missing)}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": [
                {
                    "group": step.group,
                    "step": step.step,
                    "ran": step.ran,
                    "trigger": step.trigger,
                    "produced": list(step.produced),
                    "missing": list(step.missing),
                    "skipped": list(step.skipped),
                }
                for step in self.steps
            ],
            "produced": list(self.produced),
            "missing": list(self.missing),
        }


@dataclass(frozen=True)
class WiringReport:
    """The static reading view of a pipeline: steps plus artifact inventory."""

    steps: tuple[StepWiring, ...] = ()
    artifacts: tuple[ArtifactWiring, ...] = ()
    issues: tuple[str, ...] = ()

    def filter(
        self, *, group: str | None = None, artifact: str | None = None
    ) -> WiringReport:
        """A narrowed view: one group/step or one artifact type."""
        steps = self.steps
        if group is not None:
            steps = tuple(
                item for item in steps if item.group == group or item.step == group
            )
        if artifact is not None:
            steps = tuple(
                item
                for item in steps
                if artifact in item.read_types
                or artifact in item.produces
                or artifact in item.wake_types
            )
        names = {
            name
            for item in steps
            for name in (*item.read_types, *item.produces, *item.wake_types)
        }
        artifacts = self.artifacts
        if artifact is not None:
            artifacts = tuple(item for item in artifacts if item.name == artifact)
        elif group is not None:
            artifacts = tuple(item for item in artifacts if item.name in names)
        return WiringReport(
            steps=steps,
            artifacts=artifacts,
            issues=self.issues,
        )

    def diff(self, other: WiringReport) -> WiringDiff:
        """Added/removed/changed steps and artifacts against another snapshot."""
        changes: list[WiringChange] = []
        old_steps = {(item.group, item.step): item for item in self.steps}
        new_steps = {(item.group, item.step): item for item in other.steps}
        for key in old_steps:
            name = f"{key[0]}:{key[1]}"
            if key not in new_steps:
                changes.append(WiringChange("removed", "step", name))
                continue
            fields = tuple(
                field
                for field in (
                    "stage",
                    "wake",
                    "gate",
                    "reads",
                    "produces",
                    "deletes",
                    "scope",
                    "branch",
                    "case",
                    "gate_source",
                )
                if getattr(old_steps[key], field) != getattr(new_steps[key], field)
            )
            if fields:
                changes.append(WiringChange("changed", "step", name, fields))
        for key in new_steps:
            if key not in old_steps:
                changes.append(WiringChange("added", "step", f"{key[0]}:{key[1]}"))
        old_artifacts = {item.name: item for item in self.artifacts}
        new_artifacts = {item.name: item for item in other.artifacts}
        for name in old_artifacts:
            if name not in new_artifacts:
                changes.append(WiringChange("removed", "artifact", name))
                continue
            fields = tuple(
                field
                for field in (
                    "kind",
                    "produced_by",
                    "consumed_by",
                    "required_by",
                    "issues",
                )
                if getattr(old_artifacts[name], field)
                != getattr(new_artifacts[name], field)
            )
            if fields:
                changes.append(WiringChange("changed", "artifact", name, fields))
        for name in new_artifacts:
            if name not in old_artifacts:
                changes.append(WiringChange("added", "artifact", name))
        return WiringDiff(tuple(changes))

    def overlay(self, trace: Any) -> WiringOverlay:
        """Overlay one `RunTrace` on the declared wiring.

        Text-first: marks which steps ran, their trigger type, actual writes,
        and declared outputs that never appeared. Works with any trace object
        exposing `spans` (the `RunTrace` shape).
        """
        by_step: dict[tuple[str, str], Any] = {}
        for span in getattr(trace, "spans", ()) or ():
            agent = getattr(span, "agent", "")
            for run in getattr(span, "produces", ()) or ():
                by_step.setdefault((agent, getattr(run, "name", "")), span)
        by_decision: dict[tuple[str, str], list[str]] = {}
        for decision in getattr(trace, "decisions", ()) or ():
            key = (getattr(decision, "agent", ""), getattr(decision, "step", ""))
            reason = (
                f"{getattr(decision, 'code', '')}: {getattr(decision, 'reason', '')}"
            )
            by_decision.setdefault(key, []).append(reason)
        actual: list[str] = []
        steps: list[StepOverlay] = []
        declared: list[str] = []
        for item in self.steps:
            span = by_step.get((item.group, item.step))
            produced: tuple[str, ...] = ()
            trigger = ""
            if span is not None:
                produced = tuple(
                    dict.fromkeys(
                        getattr(ref, "data_type", "")
                        for ref in getattr(span, "writes", ()) or ()
                        if getattr(ref, "data_type", "")
                    )
                )
                trigger = getattr(span, "event_artifact_type", "")
                for name in produced:
                    if name not in actual:
                        actual.append(name)
            declared.extend(item.produces)
            missing = tuple(name for name in item.produces if name not in produced)
            skipped = tuple(
                [
                    *by_decision.get((item.group, item.step), ()),
                    *(by_decision.get((item.group, ""), ()) if span is None else ()),
                ]
            )
            steps.append(
                StepOverlay(
                    group=item.group,
                    step=item.step,
                    ran=span is not None,
                    trigger=trigger,
                    produced=produced,
                    missing=missing,
                    skipped=skipped,
                )
            )
        missing_types = tuple(
            dict.fromkeys(name for name in declared if name not in actual)
        )
        return WiringOverlay(
            steps=tuple(steps),
            produced=tuple(actual),
            missing=missing_types,
        )

    @classmethod
    def schema(cls) -> dict[str, Any]:
        """A Draft 2020-12 JSON Schema for `to_dict()` snapshots."""
        strings = {"type": "array", "items": {"type": "string"}}
        step_properties: dict[str, Any] = {
            "group": {"type": "string"},
            "step": {"type": "string"},
            "kind": {"type": "string"},
            "wake": strings,
            "gate": strings,
            "reads": strings,
            "produces": strings,
            "deletes": strings,
            "scope": {"type": "string"},
            "branch": {"type": "string"},
            "case": {"type": "string"},
            "gate_source": {"type": "string"},
            "issues": strings,
            "wake_types": strings,
            "read_types": strings,
            "stage": {"type": "string"},
        }
        artifact_properties: dict[str, Any] = {
            "name": {"type": "string"},
            "kind": {
                "type": "string",
                "enum": ["seed", "terminal", "seed/terminal", "internal"],
            },
            "produced_by": strings,
            "consumed_by": strings,
            "required_by": strings,
            "issues": strings,
        }
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "urn:reactifact:wiring:v1",
            "title": "reactifact wiring snapshot",
            "description": "The stable shape of WiringReport.to_dict().",
            "type": "object",
            "additionalProperties": False,
            "required": ["schema_version", "steps", "artifacts", "issues"],
            "properties": {
                "schema_version": {"const": WIRING_SCHEMA_VERSION},
                "steps": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/step"},
                },
                "artifacts": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/artifact"},
                },
                "issues": strings,
            },
            "$defs": {
                "step": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": sorted(step_properties),
                    "properties": step_properties,
                },
                "artifact": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": sorted(artifact_properties),
                    "properties": artifact_properties,
                },
            },
        }

    def to_json(self, *, indent: int = 2) -> str:
        """Serialize the snapshot; the schema is `WiringReport.schema()`."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": WIRING_SCHEMA_VERSION,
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
                    "gate_source": item.gate_source,
                    "issues": list(item.issues),
                    "wake_types": list(item.wake_types),
                    "read_types": list(item.read_types),
                    "stage": item.stage,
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

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> WiringReport:
        """Rebuild a snapshot written by `to_dict()` (schema version 1)."""
        version = payload.get("schema_version")
        if version not in (None, WIRING_SCHEMA_VERSION):
            raise ValueError(
                f"unsupported wiring schema_version {version!r}; "
                f"expected {WIRING_SCHEMA_VERSION}"
            )
        steps = tuple(
            StepWiring(
                group=str(item.get("group", "")),
                step=str(item.get("step", "")),
                kind=str(item.get("kind", "")),
                wake=tuple(item.get("wake", ()) or ()),
                gate=tuple(item.get("gate", ()) or ()),
                reads=tuple(item.get("reads", ()) or ()),
                produces=tuple(item.get("produces", ()) or ()),
                deletes=tuple(item.get("deletes", ()) or ()),
                scope=str(item.get("scope", "")),
                branch=str(item.get("branch", "")),
                case=str(item.get("case", "")),
                gate_source=str(item.get("gate_source", "")),
                issues=tuple(item.get("issues", ()) or ()),
                wake_types=tuple(item.get("wake_types", ()) or ()),
                read_types=tuple(item.get("read_types", ()) or ()),
                stage=str(item.get("stage", "") or ""),
            )
            for item in payload.get("steps", ()) or ()
        )
        artifacts = []
        for item in payload.get("artifacts", ()) or ():
            kind = str(item.get("kind", "internal"))
            artifacts.append(
                ArtifactWiring(
                    name=str(item.get("name", "")),
                    produced_by=tuple(item.get("produced_by", ()) or ()),
                    consumed_by=tuple(item.get("consumed_by", ()) or ()),
                    required_by=tuple(item.get("required_by", ()) or ()),
                    seed=kind in {"seed", "seed/terminal"},
                    terminal=kind in {"terminal", "seed/terminal"},
                    issues=tuple(item.get("issues", ()) or ()),
                )
            )
        return cls(
            steps=steps,
            artifacts=tuple(artifacts),
            issues=tuple(payload.get("issues", ()) or ()),
        )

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
            # Artifact flow is the data graph, not only the wake graph: a seed
            # read by a step is an input edge even when a different artifact
            # wakes it. That keeps seeds (Question/Policy) connected.
            sources = (*item.wake_types, *item.read_types)
            for source in dict.fromkeys(sources):
                for target in item.produces:
                    if source == target:
                        continue
                    edge = (source, target, item.step)
                    if edge not in edges:
                        edges.append(edge)
        for source, target, label in edges:
            lines.append(f"  {_node_id(source)} -->|{label}| {_node_id(target)}")
        for artifact in self.artifacts:
            lines.append(
                f"  click {_node_id(artifact.name)} href "
                f'"#artifact-{_slug(artifact.name)}"'
            )
        return "\n".join(lines)

    def to_text(self) -> str:
        """A fixed-width table, for a terminal or a PR description."""
        step_rows = [
            [
                step_item.group,
                step_item.stage or "—",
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
                _issue_marker(artifact_item.issues) or "—",
                artifact_item.kind,
                artifact_item.name,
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
                    "stage",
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
            _table(
                ["flag", "kind", "artifact", "produced_by", "consumed_by"],
                artifact_rows,
            )
        )
        if self.issues:
            lines.append("")
            lines.append("Issues")
            lines.extend(f"  {issue}" for issue in self.issues)
        return "\n".join(lines)

    def to_markdown(self, *, heading: int = 2) -> str:
        h = "#" * heading
        lines = [
            f"{h} Nodes",
            "",
            "| group | stage | node | wake | gate | reads | produces | deletes | scope |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for step_item in self.steps:
            lines.append(
                f"| `{step_item.group}` | {step_item.stage or '—'} | "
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
                "| flag | kind | artifact | produced_by | consumed_by |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for artifact_item in self.artifacts:
            lines.append(
                f"| {_issue_marker(artifact_item.issues) or '—'} | "
                f"{artifact_item.kind} | `{artifact_item.name}` | "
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
            search = _html.escape(
                " ".join(
                    [
                        step_item.group,
                        step_item.stage,
                        step_item.step,
                        step_item.kind,
                        *step_item.wake,
                        *step_item.gate,
                        *step_item.reads,
                        *step_item.produces,
                        *step_item.deletes,
                        step_item.scope,
                        *step_item.issues,
                    ]
                ),
                quote=True,
            )
            step_rows.append(
                f'<tr data-search="{search}">'
                + cell(step_item.group, "mono")
                + cell(step_item.stage, "mono stage-cell")
                + f'<td class="mono {tone}">{marker(step_item.issues)}'
                + _html.escape(_step_label(step_item))
                + "</td>"
                + cell(", ".join(step_item.wake), "mono")
                + cell(", ".join(step_item.gate), "mono")
                + cell(", ".join(step_item.reads), "mono reads")
                + cell(", ".join(step_item.produces), "mono")
                + cell(", ".join(step_item.deletes), "mono deletes")
                + cell(step_item.scope, "mono stage-cell")
                + "</tr>"
            )
        artifact_rows = []
        for artifact_item in self.artifacts:
            tone = (
                "error"
                if any(line.startswith("!!") for line in artifact_item.issues)
                else ("warn" if artifact_item.issues else "")
            )
            search = _html.escape(
                " ".join(
                    [
                        artifact_item.name,
                        artifact_item.kind,
                        *artifact_item.produced_by,
                        *artifact_item.consumed_by,
                        *artifact_item.required_by,
                        *artifact_item.issues,
                    ]
                ),
                quote=True,
            )
            artifact_rows.append(
                f'<tr id="artifact-{_slug(artifact_item.name)}" '
                f'data-artifact="{_html.escape(artifact_item.name, quote=True)}" '
                f'data-search="{search}">'
                + f'<td class="flag {tone}">{marker(artifact_item.issues) or "—"}</td>'
                + cell(artifact_item.kind)
                + f'<td class="mono {tone}">'
                + _html.escape(artifact_item.name)
                + "</td>"
                + cell(", ".join(artifact_item.produced_by), "mono")
                + cell(", ".join(artifact_item.consumed_by), "mono")
                + "</tr>"
            )
        parts = [
            '<div class="wiring-view">',
            "<h3>Nodes</h3>",
            '<div class="wiring-scroll"><table class="wiring-table">',
            '<colgroup><col style="width:10%"><col style="width:10%">'
            '<col style="width:14%"><col style="width:17%">'
            '<col style="width:9%"><col style="width:18%">'
            '<col style="width:10%"><col style="width:7%">'
            '<col style="width:5%"></colgroup>',
            "<thead><tr><th>node</th><th>stage</th><th>contract</th><th>wake</th>"
            "<th>gate</th><th>reads</th><th>produces</th><th>deletes</th>"
            "<th>scope</th></tr></thead><tbody>",
            *step_rows,
            "</tbody></table></div>",
            "<h3>Artifacts</h3>",
            '<div class="wiring-scroll"><table class="wiring-table">',
            '<colgroup><col style="width:5%"><col style="width:9%">'
            '<col style="width:19%"><col style="width:34%">'
            '<col style="width:33%"></colgroup>',
            "<thead><tr><th>flag</th><th>kind</th><th>artifact</th>"
            "<th>produced_by</th><th>consumed_by</th></tr></thead><tbody>",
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


def _slug(value: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")
    return out or "item"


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
    groups: Iterable[Any],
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
            reads = tuple(
                _format_select(spec, wake=spec.artifact in wake_types)
                for spec in step.input_specs()
            )
            produces = tuple(_type_name(item) for item in (step.produces or ()))
            deletes = tuple(_type_name(item) for item in (step.deletes or ()))
            read_types = tuple(spec.artifact for spec in step.input_specs())
            gate = _format_gate(step)
            gate_source = ""
            if branch:
                gate_source = "branch"
                gate = tuple(item for item in gate if not item.startswith(branch_type))
                gate = (f"branch:{case}", *gate)
            elif getattr(step, "_gate_override", None) is not None:
                gate_source = "reaction"
            elif getattr(step, "_explicit_inputs", False):
                gate_source = "select"
            elif step.gate_specs():
                gate_source = "implicit"
                gate = ("implicit",)
            if gate_source in {"reaction", "select"} and gate:
                gate = tuple(f"{item} ({gate_source})" for item in gate)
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
                    gate_source=gate_source,
                    issues=issues,
                    wake_types=wake_types,
                    read_types=read_types,
                    stage=str(getattr(group, "stage", "") or ""),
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
    "StepOverlay",
    "StepWiring",
    "WiringOverlay",
    "WiringReport",
    "build_wiring",
]
