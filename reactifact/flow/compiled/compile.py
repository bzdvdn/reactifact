"""Compile a Flow definition into the native CompiledFlow runtime model."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from ...artifacts import Artifact
from ...consume import Consume
from ...expectations import build_expectation_manifest
from ...interrupt import PendingQuestion
from ...provenance import DERIVED_FROM
from ...types import type_id_of
from ..primitives import Linked
from .compiled_flow import CompiledFlow
from .group import CompiledGroup
from .node import CompiledNode
from .results import _HUMAN_NOTES_KEY


def _make_bridge_node(
    answer_type: type[BaseModel],
    marker: str,
    name: str,
) -> CompiledNode:
    async def bridge(question: Artifact[PendingQuestion]) -> Any:
        if not question.data.answered:
            return None
        answer = answer_type.model_validate(question.data.resolution_data or {})
        return Linked(
            Artifact(answer, id=f"human:{question.id}"),
            links=((DERIVED_FROM, question),),
        )

    linked_any: Any = Linked
    artifact_any: Any = Artifact
    bridge.__annotations__ = {
        "question": artifact_any[PendingQuestion],
        "return": linked_any[artifact_any[answer_type]] | None,
    }
    return CompiledNode(
        bridge,
        name=name,
        provenance=None,
        marker_base=marker,
    )


def _compile_flow(flow: Any) -> CompiledFlow:
    """Build the native compiled Flow for ``flow``."""

    extra_seeds: list[type | str] = []
    for input_port in flow._inputs:
        from ..flow import _union_parts

        extra_seeds.extend(_union_parts(input_port.base_model))

    groups: list[Any] = []
    groups_by_stage: dict[str, list[Any]] = {}
    registered = 0
    expectation_manifest = build_expectation_manifest(
        [expectation for spec in flow._nodes for expectation in spec.expectations],
        [
            expectation
            for spec in flow._nodes
            for expectation in spec.aggregate_expectations
        ],
    )
    expectation_waivers = tuple(flow._expectation_waivers)
    expectation_stage_acks = tuple(flow._stage_acks)
    waiver_policy = flow._waiver_policy
    expectation_manifest_sha256 = (
        expectation_manifest.manifest_sha256
        if expectation_manifest.expectations or expectation_manifest.aggregates
        else ""
    )

    def append_group(group: CompiledGroup, stage_name: str) -> None:
        group.stage = stage_name
        groups.append(group)
        if stage_name:
            groups_by_stage.setdefault(stage_name, []).append(group)

    def register_bridges(node: CompiledNode, group_name: str, stage_name: str) -> None:
        nonlocal registered
        marker_base = f"{flow.name}:{group_name}:{registered}"
        registered += 1
        node._marker_base = marker_base
        for index, answer_type in enumerate(node.human_answers):
            marker = f"{marker_base}:{type_id_of(answer_type)}"
            bridge_name = f"{group_name}:human:{answer_type.__name__}:{index}"

            def bridge_condition(artifact: Artifact[Any], _m: str = marker) -> bool:
                return (
                    isinstance(artifact.data, PendingQuestion)
                    and artifact.data.answered
                    and artifact.data.notes.get(_HUMAN_NOTES_KEY) == _m
                )

            bridge_consume = Consume(PendingQuestion, condition=bridge_condition)
            bridge_node = _make_bridge_node(answer_type, marker, bridge_name)
            append_group(
                CompiledGroup(bridge_node, consumes=[bridge_consume]), stage_name
            )

    for spec in flow._nodes:
        wake = flow._wake_for_spec(spec)
        node = CompiledNode(
            spec.fn,
            name=spec.name,
            bindings=spec.bindings,
            priority=spec.priority,
            concurrency_limit=spec.concurrency_limit,
            capabilities=spec.capabilities,
            retry=spec.retry,
            timeout=spec.timeout,
            scope=spec.scope,
            provenance=spec.provenance,
            expectations=spec.expectations,
            aggregate_expectations=spec.aggregate_expectations,
            on_expectation_violation=spec.on_expectation_violation,
            quarantine_policy=spec.quarantine_policy,
            expectation_manifest_sha256=expectation_manifest_sha256,
            expectation_waivers=[
                waiver
                for waiver in expectation_waivers
                if waiver.consumer in {spec.name, "*"}
            ],
        )
        consumes = list(wake or (node.gate_specs() or ()))
        group = CompiledGroup(node, consumes=consumes)
        group.name = spec.name
        append_group(group, spec.stage)
        register_bridges(node, group.name, spec.stage)

    start_spec = flow._start_spec()
    if start_spec is not None:
        seed_model = flow._seed_model(start_spec)
    else:
        seed = flow._input_seed_model()
        if seed is None:
            raise TypeError(f"Flow {flow.name!r}: no nodes to start")
        seed_model = seed

    answer_model, finish_spec = flow._finish_target()
    if finish_spec is None and not any(
        answer_model in tuple(getattr(step, "produces", None) or ())
        for group in groups
        for step in tuple(getattr(group, "steps", None) or ())
    ):
        raise TypeError(
            f"Flow {flow.name!r}: no node produces output {answer_model.__name__}"
        )

    from ...runtime.schedule import Stage

    stages: list[Stage] = []
    for stage_spec in flow._stages:
        stage_groups = groups_by_stage.get(stage_spec.name, [])
        if not stage_groups:
            raise ValueError(
                f"Flow {flow.name!r}: stage {stage_spec.name!r} has no nodes"
            )
        stages.append(
            Stage(
                stage_spec.name,
                stage_groups,
                reopen=stage_spec.reopen,
                wake=stage_spec.wake,
            )
        )
    if stages:
        groups = [group for stage in stages for group in stage.groups]

    compiled = CompiledFlow(
        name=flow.name,
        seed_type=seed_model,
        answer_type=answer_model,
        allow_cycles=flow.allow_cycles,
        extra_seed_types=tuple(dict.fromkeys(extra_seeds)),
        extra_terminal_types=flow._terminal_models(),
        groups=groups,
        stages=stages,
        expectation_manifest=expectation_manifest,
        expectation_waivers=expectation_waivers,
        expectation_stage_acks=expectation_stage_acks,
        waiver_policy=waiver_policy,
    )
    return compiled


def compile_flow(flow: Any) -> CompiledFlow:
    return _compile_flow(flow)
