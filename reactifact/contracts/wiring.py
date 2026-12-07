"""Human-readable wiring views: steps and the artifact types they connect.

`ContractReport` is the structured/JSON contract. This module is its
reading-oriented sibling: one compact row per step (`wake`, `gate`, `reads`,
`produces`) and one row per artifact (`seed`/`internal`/`terminal`, who
produces and consumes it). Nothing here changes the runtime or the authoring
surface; both views are derived from `Group`/`Step` declarations.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..consume import Consume
from ..group import Agent
from ..selector import describe_condition
from ..step import Step
from ..step.select import SelectSpec


def _type_name(value: Any) -> str:
    return getattr(value, "__name__", str(value))


def _format_select(spec: SelectSpec) -> str:
    text = spec.artifact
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


def _format_wake(group: Agent) -> tuple[str, ...]:
    if group.consumes:
        return tuple(_format_consume(consume) for consume in group.consumes)
    seen: list[str] = []
    for trigger in group.triggers:
        if trigger.artifact_type is None:
            continue
        name = _type_name(trigger.artifact_type)
        if name not in seen:
            seen.append(name)
    return tuple(seen)


def _format_gate(step: Step) -> tuple[str, ...]:
    override = getattr(step, "_gate_override", None)
    if override is not None:
        return tuple(_format_consume(consume) for consume in override)
    if getattr(step, "_explicit_inputs", False):
        return tuple(_format_consume(consume) for consume in step.gate_specs() or ())
    return ()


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

    @property
    def signature(self) -> str:
        """`step: reads -> produces`, the compact one-line form."""
        reads = ", ".join(self.reads) or "—"
        produces = ", ".join(self.produces) or "—"
        return f"{self.step}: {reads} -> {produces}"


@dataclass(frozen=True)
class ArtifactWiring:
    """One artifact type and the steps that produce/consume it."""

    name: str
    produced_by: tuple[str, ...] = ()
    consumed_by: tuple[str, ...] = ()
    seed: bool = False
    terminal: bool = False

    @property
    def kind(self) -> str:
        if self.seed and self.terminal:
            return "seed/terminal"
        if self.seed:
            return "seed"
        if self.terminal:
            return "terminal"
        return "internal"


@dataclass(frozen=True)
class WiringReport:
    """The static reading view of a pipeline: steps plus artifact inventory."""

    steps: tuple[StepWiring, ...] = ()
    artifacts: tuple[ArtifactWiring, ...] = ()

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
                }
                for item in self.steps
            ],
            "artifacts": [
                {
                    "name": item.name,
                    "kind": item.kind,
                    "produced_by": list(item.produced_by),
                    "consumed_by": list(item.consumed_by),
                }
                for item in self.artifacts
            ],
        }

    def to_text(self) -> str:
        """A fixed-width table, for a terminal or a PR description."""
        step_rows = [
            [
                step_item.group,
                step_item.step,
                _join(step_item.wake),
                _join(step_item.gate),
                _join(step_item.reads),
                _join(step_item.produces),
            ]
            for step_item in self.steps
        ]
        artifact_rows = [
            [
                artifact_item.kind,
                artifact_item.name,
                _join(artifact_item.produced_by),
                _join(artifact_item.consumed_by),
            ]
            for artifact_item in self.artifacts
        ]
        lines = [
            "Steps",
            _table(["group", "step", "wake", "gate", "reads", "produces"], step_rows),
        ]
        lines.append("")
        lines.append("Artifacts")
        lines.append(
            _table(["kind", "artifact", "produced_by", "consumed_by"], artifact_rows)
        )
        return "\n".join(lines)

    def to_markdown(self) -> str:
        lines = [
            "## Steps",
            "",
            "| group | step | wake | gate | reads | produces |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for step_item in self.steps:
            lines.append(
                f"| `{step_item.group}` | `{step_item.step}` | "
                f"{_join(step_item.wake)} | {_join(step_item.gate)} | "
                f"{_join(step_item.reads)} | {_join(step_item.produces)} |"
            )
        lines.extend(
            [
                "",
                "## Artifacts",
                "",
                "| kind | artifact | produced_by | consumed_by |",
                "| --- | --- | --- | --- |",
            ]
        )
        for artifact_item in self.artifacts:
            lines.append(
                f"| {artifact_item.kind} | `{artifact_item.name}` | "
                f"{_join(artifact_item.produced_by)} | "
                f"{_join(artifact_item.consumed_by)} |"
            )
        return "\n".join(lines) + "\n"


def _join(values: Iterable[str]) -> str:
    return ", ".join(values) if values else "—"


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
    agents: Iterable[Agent],
    *,
    seeds: Iterable[type | str] = (),
    terminal: Iterable[type | str] = (),
    infer_roles: bool = False,
) -> WiringReport:
    """Derive the step/artifact reading view from wired groups.

    `seeds`/`terminal` come from the pipeline definition. With
    `infer_roles=True` (the CLI path, where only agents are loaded), a type
    consumed but never produced is a seed, and a type produced but never
    consumed is terminal.
    """
    groups = list(agents)
    seed_names = [_type_name(item) for item in seeds]
    terminal_names = [_type_name(item) for item in terminal]
    steps: list[StepWiring] = []
    produced_by: dict[str, list[str]] = {}
    consumed_by: dict[str, list[str]] = {}
    order: list[str] = []

    def remember(name: str) -> None:
        if name not in order:
            order.append(name)

    for group in groups:
        wake = _format_wake(group)
        for consume in group.consumes:
            if consume.artifact_type is not None:
                name = _type_name(consume.artifact_type)
                remember(name)
                _append(consumed_by, name, group.name)
        for step in group.steps or ():
            reads = tuple(_format_select(spec) for spec in step.input_specs())
            produces = tuple(_type_name(item) for item in (step.produces or ()))
            deletes = tuple(_type_name(item) for item in (step.deletes or ()))
            steps.append(
                StepWiring(
                    group=group.name,
                    step=step.name,
                    kind=(
                        "function"
                        if getattr(step, "_func", None) is not None
                        else type(step).__name__
                    ),
                    wake=wake,
                    gate=_format_gate(step),
                    reads=reads,
                    produces=produces,
                    deletes=deletes,
                )
            )
            for spec in step.input_specs():
                remember(spec.artifact)
                _append(consumed_by, spec.artifact, group.name)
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
            seed=name in seed_set,
            terminal=name in terminal_set,
        )
        for name in order
    )
    return WiringReport(steps=tuple(steps), artifacts=artifacts)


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
