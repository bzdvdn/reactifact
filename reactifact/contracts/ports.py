"""Shared typed-port labels and signature helpers for contract views."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .models import (
    AgentContract,
    ContractReport,
    PortContract,
    StageContract,
    StepContract,
)


def _dedupe_ports(ports: Iterable[PortContract]) -> tuple[PortContract, ...]:
    return tuple(dict.fromkeys(ports))


def _slug(value: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")
    return out or "item"


def _port_label(port: PortContract, *, input_port: bool) -> str:
    events = "|".join(port.events)
    text = port.artifact + (f".{events}" if events else "")
    if port.collection:
        text += "[]"
    if input_port and not port.required and not port.collection:
        text += "?"
    if port.read_only:
        text += " (read)"
    if port.join:
        text += " [join]"
    if port.debounce:
        text += " [debounce]"
    if port.include_subclasses:
        text += " [subclasses]"
    if port.unscoped:
        text += " [unscoped]"
    if port.condition:
        text += f" where {port.condition}"
    return text


def _port_signature(port: PortContract) -> str:
    events = "|".join(port.events)
    return port.artifact + (f".{events}" if events else "")


def _step_inputs(step: StepContract) -> tuple[PortContract, ...]:
    if step.inputs:
        return step.inputs
    result: list[PortContract] = []
    for consume in (*step.on, *step.consumes):
        if any(item.artifact == consume.artifact for item in result):
            continue
        result.append(
            PortContract(
                artifact=consume.artifact,
                events=consume.events or ("created", "updated"),
                read_only=not consume.wakes,
                debounce=consume.debounce,
                condition=consume.condition,
                include_subclasses=consume.include_subclasses,
            )
        )
    return tuple(result)


def _step_outputs(step: StepContract) -> tuple[PortContract, ...]:
    if step.outputs:
        return step.outputs
    return tuple(PortContract(artifact=name) for name in step.produces)


def _group_inputs(group: AgentContract) -> tuple[PortContract, ...]:
    result: list[PortContract] = []
    for step in group.steps:
        result.extend(_step_inputs(step))
    return _dedupe_ports(result)


def _group_outputs(group: AgentContract) -> tuple[PortContract, ...]:
    result: list[PortContract] = []
    for step in group.steps:
        result.extend(_step_outputs(step))
    return _dedupe_ports(result)


def _signature_for_ports(
    inputs: Sequence[PortContract], outputs: Sequence[PortContract]
) -> str:
    incoming = ", ".join(dict.fromkeys(_port_signature(port) for port in inputs)) or "—"
    outgoing = (
        ", ".join(dict.fromkeys(_port_signature(port) for port in outputs)) or "—"
    )
    return f"{incoming} → {outgoing}"


def _group_signature(group: AgentContract) -> str:
    return _signature_for_ports(_group_inputs(group), _group_outputs(group))


def _edge_label(port: PortContract, *, input_port: bool) -> str:
    label = "|".join(port.events) or "created"
    flags: list[str] = []
    if input_port and port.read_only:
        flags.append("read")
    if input_port and port.join:
        flags.append("join")
    if port.debounce:
        flags.append("debounce")
    if port.unscoped:
        flags.append("unscoped")
    if flags:
        label += " · " + ",".join(flags)
    return label


def _report_stages(report: ContractReport) -> tuple[StageContract, ...]:
    if report.stages:
        return report.stages
    order: list[str] = []
    nodes: dict[str, list[str]] = {}
    for group in report.agents:
        if not group.stage:
            continue
        if group.stage not in nodes:
            order.append(group.stage)
            nodes[group.stage] = []
        nodes[group.stage].append(group.name)
    return tuple(
        StageContract(name=name, order=index, nodes=tuple(nodes[name]))
        for index, name in enumerate(order)
    )


def _endpoint_names(report: ContractReport, *, seed: bool) -> tuple[str, ...]:
    schema = report.seed_schema if seed else report.answer_schema
    if isinstance(schema, dict):
        title = schema.get("title")
        if isinstance(title, str) and title:
            return (title,)
    if report.wiring is not None:
        if seed:
            return tuple(item.name for item in report.wiring.artifacts if item.seed)
        return tuple(item.name for item in report.wiring.artifacts if item.terminal)
    return ()


__all__ = [
    "_dedupe_ports",
    "_endpoint_names",
    "_edge_label",
    "_group_inputs",
    "_group_outputs",
    "_group_signature",
    "_port_label",
    "_port_signature",
    "_report_stages",
    "_signature_for_ports",
    "_slug",
    "_step_inputs",
    "_step_outputs",
]
