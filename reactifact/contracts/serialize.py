"""JSON-ready dict snapshots for contract reports."""

from __future__ import annotations

from typing import Any

from ..expectations import waiver_renewal_statuses
from ..expectations.stages import stage_ack_summary
from ..flow.specs import SelectSpec
from .models import (
    AgentContract,
    BranchContract,
    ConsumeContract,
    ContractReport,
    PortContract,
    StageContract,
)


def _branch_dict(branch: BranchContract) -> dict[str, Any]:
    return {
        "name": branch.name,
        "on": branch.on,
        "default": branch.default,
        "cases": [
            {
                "case": case.case,
                "outputs": list(case.outputs),
                "agents": list(case.agents),
                "default": case.default,
            }
            for case in branch.cases
        ],
    }


def _stage_dict(stage: StageContract) -> dict[str, Any]:
    return {
        "name": stage.name,
        "order": stage.order,
        "reopen": stage.reopen,
        "wake": stage.wake,
        "nodes": list(stage.nodes),
    }


def _port_dict(port: PortContract) -> dict[str, Any]:
    return {
        "artifact": port.artifact,
        "events": list(port.events),
        "required": port.required,
        "collection": port.collection,
        "unscoped": port.unscoped,
        "read_only": port.read_only,
        "debounce": port.debounce,
        "condition": port.condition,
        "include_subclasses": port.include_subclasses,
        "join": port.join,
    }


def _read_dict(read: SelectSpec) -> dict[str, Any]:
    return {
        "artifact": read.artifact,
        "mode": read.mode,
        "events": list(read.events),
        "condition": read.condition,
        "condition_data": read.condition_data,
        "include_subclasses": read.include_subclasses,
        "unscoped": read.unscoped,
        "idempotent": read.idempotent,
        "after_delete": read.after_delete,
        "read_only": read.read_only,
        "gate": read.gate,
        "gate_source": read.gate_source,
        "required": read.required,
        "debounce": read.debounce,
    }


def _group_dict(group: AgentContract) -> dict[str, Any]:
    return {
        "name": group.name,
        "kind": group.kind,
        "stage": group.stage,
        "consumes": [_consume_dict(item) for item in group.consumes],
        "produces": list(group.produces),
        "deletes": list(group.deletes),
        "steps": [
            {
                "name": step.name,
                "kind": step.kind,
                "on": [_consume_dict(item) for item in step.on],
                "consumes": [_consume_dict(item) for item in step.consumes],
                "produces": list(step.produces),
                "deletes": list(step.deletes),
                "reads": [_read_dict(item) for item in step.reads],
                "inputs": [_port_dict(item) for item in step.inputs],
                "outputs": [_port_dict(item) for item in step.outputs],
                "tools": [
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "destructive": tool.destructive,
                        "timeout": tool.timeout,
                        "retry": tool.retry,
                        "schema": tool.schema,
                    }
                    for tool in step.tools
                ],
                "priority": step.priority,
                "timeout": step.timeout,
                "retry": step.retry,
            }
            for step in group.steps
        ],
    }


def _consume_dict(consume: ConsumeContract) -> dict[str, Any]:
    return {
        "artifact": consume.artifact,
        "kind": consume.kind,
        "wakes": consume.wakes,
        "condition": consume.condition,
        "debounce": consume.debounce,
        "include_subclasses": consume.include_subclasses,
        "events": list(consume.events),
    }


def report_to_dict(report: ContractReport) -> dict[str, Any]:
    groups = [_group_dict(group) for group in report.agents]
    payload: dict[str, Any] = {"agents": groups}
    if report.seed_schema is not None:
        payload["seed"] = report.seed_schema
    if report.answer_schema is not None:
        payload["answer"] = report.answer_schema
    if report.branches:
        payload["branches"] = [_branch_dict(branch) for branch in report.branches]
    if report.wiring is not None:
        payload["wiring"] = report.wiring.to_dict()
    if report.stages:
        payload["stages"] = [_stage_dict(stage) for stage in report.stages]
    if report.expectation_waivers:
        payload["expectation_waivers"] = [
            waiver.model_dump(mode="json") for waiver in report.expectation_waivers
        ]
        payload["expectation_waiver_statuses"] = [
            status.to_dict()
            for status in waiver_renewal_statuses(
                report.expectation_waivers, report.waiver_policy
            )
        ]
    if report.expectation_manifest_sha256:
        payload["expectation_manifest_sha256"] = report.expectation_manifest_sha256
    if report.waiver_policy is not None:
        payload["waiver_policy"] = report.waiver_policy.model_dump(mode="json")
    if report.expectations:
        payload["expectations"] = [
            {
                "id": item.id,
                "kind": item.kind,
                "artifact_type": item.artifact_type,
                "artifact_type_id": item.artifact_type_id,
                "aggregate": item.aggregate,
                "severity": item.severity,
                "effective_severity": item.effective_severity,
                "warn_until": item.warn_until,
                "owner": item.owner,
                "promoted": item.promoted,
                "acknowledged": item.acknowledged,
            }
            for item in report.expectations
        ]
    if report.expectation_stage_acks:
        payload["expectation_stage_acks"] = [
            ack.model_dump(mode="json") for ack in report.expectation_stage_acks
        ]
        payload["expectation_stage_ack_summary"] = (
            dict(report.expectation_stage_ack_summary)
            if report.expectation_stage_ack_summary
            else stage_ack_summary(report.expectation_stage_acks)
        )
    return payload


__all__ = ["report_to_dict"]
