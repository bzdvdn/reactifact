"""Node expectation, quarantine and aggregate expectation evaluation."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ...artifacts import Artifact
from ...context import Context
from ...decisions import record_decision
from ...effects import Effects
from ...expectations import (
    ExpectationAction,
    ExpectationViolation,
    QuarantineMarker,
    evaluate_aggregate_expectation,
    evaluate_expectation,
)
from ...patches import Create
from ...patches import Update as UpdatePatch
from ...types import type_id_of

if TYPE_CHECKING:
    from .node import CompiledNode


def evaluate_expectations(
    node: CompiledNode,
    context: Context,
    effects: Effects,
    before_operations: int,
) -> None:
    if not node.expectations:
        return
    produced: list[tuple[str, Any, int]] = []
    for op in effects.operations[before_operations:]:
        if isinstance(op, Create):
            artifact_id = op.id or op.artifact_id or ""
            existing = context.get(artifact_id) if artifact_id else None
            version = existing.version + 1 if existing is not None else 0
            produced.append((artifact_id, op.data, version))
        elif isinstance(op, UpdatePatch):
            artifact_id = op.artifact_id
            existing = context.get(artifact_id)
            version = existing.version + 1 if existing is not None else 0
            produced.append((artifact_id, op.new_data, version))
    for expectation in node.expectations:
        for artifact_id, data, version in produced:
            result = evaluate_expectation(
                expectation,
                data,
                artifact_id=artifact_id,
                artifact_version=version,
                manifest_sha256=node.expectation_manifest_sha256,
            )
            if result is None or result.passed:
                continue
            record_decision(
                "expectation_failed",
                agent=node.name,
                step=node.name,
                reason=result.message,
                detail={
                    "expectation_id": result.expectation_id,
                    "artifact_id": result.artifact_id,
                    "artifact_type": result.artifact_type,
                    "op": result.op.value,
                    "field": result.field,
                    "action": node.on_expectation_violation.value,
                    "manifest_sha256": result.manifest_sha256,
                },
            )
            if node.on_expectation_violation is ExpectationAction.BLOCK:
                raise ExpectationViolation(result)
            result_id = (
                f"expectation-result:{node.name}:{result.expectation_id}:"
                f"{result.artifact_id}:{result.artifact_version}"
            )
            effects.create_once(result, id=result_id)
            if node.on_expectation_violation is ExpectationAction.QUARANTINE:
                marker = QuarantineMarker(
                    expectation_id=result.expectation_id,
                    artifact_id=result.artifact_id,
                    artifact_type=result.artifact_type,
                    artifact_type_id=result.artifact_type_id,
                    artifact_version=result.artifact_version,
                    reason=result.message,
                    owner=expectation.owner,
                    manifest_sha256=result.manifest_sha256,
                )
                effects.create_once(
                    marker,
                    id=(
                        f"quarantine:{node.name}:{result.expectation_id}:"
                        f"{result.artifact_id}:{result.artifact_version}"
                    ),
                )


def propagate_quarantine(
    node: CompiledNode,
    effects: Effects,
    before_operations: int,
    input_markers: Sequence[Artifact[QuarantineMarker]],
) -> None:
    produced: list[tuple[str, Any, int]] = []
    context = effects.context if hasattr(effects, "context") else None
    for op in effects.operations[before_operations:]:
        if isinstance(op, Create):
            artifact_id = op.id or op.artifact_id or ""
            existing = context.get(artifact_id) if context and artifact_id else None
            version = existing.version + 1 if existing is not None else 0
            produced.append((artifact_id, op.data, version))
        elif isinstance(op, UpdatePatch):
            artifact_id = op.artifact_id
            existing = context.get(artifact_id) if context else None
            version = existing.version + 1 if existing is not None else 0
            produced.append((artifact_id, op.new_data, version))
    for artifact_id, data, version in produced:
        for marker_artifact in input_markers:
            source = marker_artifact.data
            marker = QuarantineMarker(
                expectation_id=source.expectation_id,
                artifact_id=artifact_id,
                artifact_type=type(data).__name__,
                artifact_type_id=type_id_of(type(data)),
                artifact_version=version,
                reason=f"propagated from quarantined {source.artifact_id}",
                owner=source.owner,
                manifest_sha256=source.manifest_sha256,
                propagated_from=source.artifact_id or marker_artifact.id,
            )
            effects.create_once(
                marker,
                id=(
                    f"quarantine:{node.name}:{source.expectation_id}:"
                    f"{artifact_id}:{marker_artifact.id}"
                ),
            )


def evaluate_aggregate_expectations(
    node: CompiledNode,
    context: Context,
    effects: Effects,
    before_operations: int,
) -> None:
    if not node.aggregate_expectations:
        return
    produced: list[tuple[str, Any]] = []
    for op in effects.operations[before_operations:]:
        if isinstance(op, Create):
            produced.append((op.id or op.artifact_id or "", op.data))
        elif isinstance(op, UpdatePatch):
            produced.append((op.artifact_id, op.new_data))
    produced_ids = {artifact_id for artifact_id, _ in produced if artifact_id}
    candidates = [
        artifact.data
        for artifact in context.list_artifacts()
        if artifact.id not in produced_ids
    ]
    candidates.extend(data for _, data in produced)
    for expectation in node.aggregate_expectations:
        result = evaluate_aggregate_expectation(
            expectation,
            candidates,
            manifest_sha256=node.expectation_manifest_sha256,
        )
        if result.passed:
            continue
        record_decision(
            "expectation_failed",
            agent=node.name,
            step=node.name,
            reason=result.message,
            detail={
                "expectation_id": result.expectation_id,
                "artifact_type": result.artifact_type,
                "aggregate": result.aggregate,
                "op": result.op.value,
                "field": result.field,
                "action": node.on_expectation_violation.value,
                "manifest_sha256": result.manifest_sha256,
            },
        )
        if node.on_expectation_violation is ExpectationAction.BLOCK:
            raise ExpectationViolation(result)
        result_id = f"expectation-result:{node.name}:{result.expectation_id}:aggregate"
        effects.create_once(result, id=result_id)
        if node.on_expectation_violation is ExpectationAction.QUARANTINE:
            marker = QuarantineMarker(
                expectation_id=result.expectation_id,
                artifact_type=result.artifact_type,
                artifact_type_id=result.artifact_type_id,
                reason=result.message,
                owner=expectation.owner,
                manifest_sha256=result.manifest_sha256,
                aggregate=result.aggregate,
            )
            effects.create_once(
                marker,
                id=(f"quarantine:{node.name}:{result.expectation_id}:aggregate"),
            )
