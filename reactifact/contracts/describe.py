"""Derive static `ContractReport` models from compiled Flow nodes."""

from __future__ import annotations

import types
from collections.abc import Sequence
from typing import Annotated, Any, Union, get_args, get_origin

from ..branching.cases import case_label, case_matches
from ..consume import Consume, CorrelatedConsume
from ..selector import describe_condition
from .models import (
    AgentContract,
    BranchCaseContract,
    BranchContract,
    ConsumeContract,
    ContractReport,
    PortContract,
    StageContract,
    StepContract,
    ToolContract,
)
from .ports import _dedupe_ports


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
    if isinstance(value, str):
        return value.rsplit("_", 1)[-1] if "_" in value else value
    return str(event)


def _event_names(events: Any) -> tuple[str, ...]:
    if not events:
        return ()
    values = (events,) if isinstance(events, str) else events
    return tuple(dict.fromkeys(_event_label(event) for event in values))


def _type_name(value: Any) -> str:
    return getattr(value, "__name__", str(value))


def _retry_dict(policy: Any) -> dict[str, Any] | None:
    if policy is None:
        return None
    return {
        "max_attempts": getattr(policy, "max_attempts", None),
        "backoff": getattr(policy, "backoff", None),
        "max_backoff": getattr(policy, "max_backoff", None),
    }


def _consume_contract(value: Any) -> ConsumeContract:
    if isinstance(value, CorrelatedConsume):
        return ConsumeContract(
            artifact=" & ".join(_type_name(part) for part in value.require),
            kind=type(value).__name__,
            wakes=value.wakes,
            debounce=value.debounce,
            events=_event_names(getattr(value, "event_types", ())),
        )
    if isinstance(value, Consume):
        condition = value.condition
        return ConsumeContract(
            artifact=_type_name(value.artifact_type),
            kind=type(value).__name__,
            wakes=value.wakes,
            condition=describe_condition(condition),
            debounce=value.debounce,
            include_subclasses=value.include_subclasses,
            events=_event_names(getattr(value, "event_types", ())),
        )
    return ConsumeContract(artifact=_type_name(value), kind="ArtifactType")


def _consumes(values: Any) -> tuple[ConsumeContract, ...]:
    return tuple(_consume_contract(value) for value in (values or ()))


def _tool_contracts(tools: Any) -> tuple[ToolContract, ...]:
    values = tools.values() if isinstance(tools, dict) else (tools or ())
    result: list[ToolContract] = []
    for tool in values:
        result.append(
            ToolContract(
                name=getattr(tool, "name", type(tool).__name__),
                description=getattr(tool, "description", "") or "",
                destructive=bool(getattr(tool, "destructive", False)),
                timeout=getattr(tool, "timeout", None),
                retry=_retry_dict(getattr(tool, "retry", None)),
                schema=dict(getattr(tool, "schema", {}) or {}),
            )
        )
    return tuple(result)


def _ports_from_source(source: object) -> tuple[Any, ...]:
    if source is None:
        return ()
    ports = getattr(source, "ports", None)
    if ports is not None and not hasattr(source, "base_model"):
        result: list[Any] = []
        for item in ports:
            result.extend(_ports_from_source(item))
        return tuple(result)
    if not hasattr(source, "base_model") and hasattr(source, "created"):
        return _ports_from_source(source.created)
    if hasattr(source, "base_model"):
        return (source,)
    return ()


def _model_names(model: object) -> tuple[str, ...]:
    origin = get_origin(model)
    if origin in (types.UnionType, Union):
        result: list[str] = []
        for part in get_args(model):
            if part is type(None):
                continue
            result.extend(_model_names(part))
        return tuple(dict.fromkeys(result))
    if isinstance(model, type):
        return (model.__name__,)
    return (str(model),)


def _group_consumes(step: Any, group: Any) -> tuple[Any, ...]:
    values = getattr(group, "consumes", None) if group is not None else None
    if values:
        return tuple(values)
    effective = getattr(step, "_effective_consumes", None)
    if effective:
        return tuple(effective)
    return tuple(step.gate_specs() or step.wake_specs() or ())


def _matching_consume(consumes: Sequence[Any], artifact: str) -> Any | None:
    for consume in consumes:
        if isinstance(consume, CorrelatedConsume):
            if any(_type_name(part) == artifact for part in consume.require):
                return consume
        elif _type_name(getattr(consume, "artifact_type", None)) == artifact:
            return consume
    return None


def _input_ports(step: Any, group: Any) -> tuple[PortContract, ...]:
    bindings = dict(getattr(step, "bindings", {}) or {})
    signature = getattr(step, "_signature", None)
    hints = getattr(step, "_hints", None)
    consumes = _group_consumes(step, group)
    if signature is None or hints is None:
        return tuple(
            PortContract(
                artifact=spec.artifact,
                events=tuple(spec.events or ("created", "updated")),
                required=spec.required,
                collection=spec.collection,
                unscoped=spec.unscoped,
                read_only=spec.read_only,
                debounce=spec.debounce,
                condition=spec.condition,
            )
            for spec in (step.input_specs() or ())
        )

    from ..flow.compiled import _annotation_types, _is_unscoped

    result: list[PortContract] = []
    skipped = {"self", "call", "step_call", "context", "effects", "inputs", "trigger"}
    for param_name, param in signature.parameters.items():
        if param_name in skipped:
            continue
        annotation = hints.get(param_name, param.annotation)
        unscoped = _is_unscoped(annotation)
        base = annotation
        if get_origin(base) is Annotated:
            base = get_args(base)[0]
        if type(base).__name__ == "Latest":
            continue
        types_, is_collection, is_optional = _annotation_types(annotation)
        if not types_:
            continue
        origin = get_origin(base)
        is_union = origin in (types.UnionType, Union)
        required = (
            not is_collection and not is_optional and not is_union and len(types_) == 1
        )
        source = bindings.get(param_name)
        if source is not None:
            for port in _ports_from_source(source):
                condition = getattr(port, "condition", None)
                join = getattr(port, "join", None)
                for name in _model_names(getattr(port, "base_model", None)):
                    result.append(
                        PortContract(
                            artifact=name,
                            events=(getattr(port, "event", "created") or "created",),
                            required=required,
                            collection=is_collection,
                            unscoped=unscoped,
                            read_only=not bool(getattr(port, "trigger", True)),
                            debounce=bool(
                                getattr(port, "debounced", False)
                                or getattr(join, "debounce", False)
                            ),
                            condition=describe_condition(condition)
                            if condition is not None
                            else "",
                            include_subclasses=bool(
                                getattr(port, "include_subclasses", False)
                            ),
                            join=join is not None,
                        )
                    )
            continue
        for artifact_type in types_:
            name = artifact_type.__name__
            consume = _matching_consume(consumes, name)
            if consume is not None:
                events = _event_names(getattr(consume, "event_types", ())) or (
                    "created",
                    "updated",
                )
                condition = getattr(consume, "condition", None)
                result.append(
                    PortContract(
                        artifact=name,
                        events=events,
                        required=required,
                        collection=is_collection,
                        unscoped=unscoped,
                        read_only=not bool(getattr(consume, "wakes", True)),
                        debounce=bool(getattr(consume, "debounce", False)),
                        condition=describe_condition(condition)
                        if condition is not None
                        else "",
                        include_subclasses=bool(
                            getattr(consume, "include_subclasses", False)
                        ),
                    )
                )
            else:
                result.append(
                    PortContract(
                        artifact=name,
                        events=("created", "updated"),
                        required=required,
                        collection=is_collection,
                        unscoped=unscoped,
                    )
                )
    return _dedupe_ports(result)


def _output_ports(step: Any, produces: tuple[str, ...]) -> tuple[PortContract, ...]:
    events = tuple(getattr(step, "return_events", ()) or ())
    if events:
        return _dedupe_ports(
            PortContract(artifact=_type_name(model), events=(_event_label(event),))
            for model, event in events
        )
    return tuple(PortContract(artifact=name) for name in produces)


def _step_contract(step: Any, group: Any = None) -> StepContract:
    produces = tuple(
        _type_name(item) for item in (getattr(step, "produces", None) or ())
    )
    effective = getattr(step, "_effective_consumes", None)
    if effective is None:
        effective = step.gate_specs() or step.wake_specs()
    return StepContract(
        name=getattr(step, "name", "") or type(step).__name__,
        kind=type(step).__name__,
        on=(),
        consumes=_consumes(effective),
        produces=produces,
        deletes=tuple(
            _type_name(item) for item in (getattr(step, "deletes", None) or ())
        ),
        tools=_tool_contracts(getattr(step, "tools", None)),
        priority=int(getattr(step, "priority", 0) or 0),
        timeout=getattr(step, "timeout", None),
        retry=_retry_dict(getattr(step, "retry", None)),
        reads=step.input_specs(),
        inputs=_input_ports(step, group),
        outputs=_output_ports(step, produces),
    )


def _group_contract(group: Any) -> AgentContract:
    steps = tuple(
        _step_contract(step, group) for step in (getattr(group, "steps", None) or ())
    )
    produces = tuple(dict.fromkeys(name for step in steps for name in step.produces))
    deletes = tuple(dict.fromkeys(name for step in steps for name in step.deletes))
    return AgentContract(
        name=getattr(group, "name", "") or type(group).__name__,
        kind=type(group).__name__,
        stage=str(getattr(group, "stage", "") or ""),
        consumes=_consumes(getattr(group, "consumes", None)),
        produces=produces,
        deletes=deletes,
        steps=steps,
    )


def _branch_contract(branch: Any) -> BranchContract:
    outputs = getattr(branch, "outputs", {}) or {}
    default = getattr(branch, "default", None)
    cases = tuple(
        BranchCaseContract(
            case=case_label(case),
            outputs=tuple(_type_name(item) for item in outputs.get(case, ())),
            agents=tuple(getattr(agent, "name", "") for agent in case_agents),
            default=default is not None and case_matches(case, default),
        )
        for case, case_agents in (getattr(branch, "cases", {}) or {}).items()
    )
    return BranchContract(
        name=getattr(branch, "name", ""),
        on=_type_name(getattr(branch, "on", "")),
        cases=cases,
        default=case_label(default) if default is not None else None,
    )


def _stage_contracts(
    contracts: Sequence[AgentContract],
    stages: Sequence[Any],
) -> tuple[StageContract, ...]:
    if stages:
        result: list[StageContract] = []
        for index, stage in enumerate(stages):
            name = str(getattr(stage, "name", "") or "")
            raw_groups = getattr(stage, "groups", None)
            if raw_groups is not None:
                nodes = tuple(getattr(group, "name", "") or "" for group in raw_groups)
            else:
                nodes = tuple(
                    contract.name for contract in contracts if contract.stage == name
                )
            result.append(
                StageContract(
                    name=name,
                    order=index,
                    reopen=bool(getattr(stage, "reopen", False)),
                    wake=str(getattr(stage, "wake", "turn") or "turn"),
                    nodes=nodes,
                )
            )
        return tuple(result)
    order: list[str] = []
    nodes_by_stage: dict[str, list[str]] = {}
    for contract in contracts:
        if not contract.stage:
            continue
        if contract.stage not in nodes_by_stage:
            order.append(contract.stage)
            nodes_by_stage[contract.stage] = []
        nodes_by_stage[contract.stage].append(contract.name)
    return tuple(
        StageContract(
            name=name,
            order=index,
            nodes=tuple(nodes_by_stage[name]),
        )
        for index, name in enumerate(order)
    )


def describe_contracts(
    agents: Sequence[Any] | None = None,
    *,
    branches: Sequence[Any] = (),
    stages: Sequence[Any] = (),
) -> ContractReport:
    """Describe the declared surface of `agents` (no run, no LLM)."""
    from .wiring import build_wiring

    units = tuple(agents or ())
    contracts = tuple(_group_contract(group) for group in units)
    return ContractReport(
        agents=contracts,
        branches=tuple(_branch_contract(branch) for branch in branches),
        wiring=build_wiring(units, infer_roles=True),
        stages=_stage_contracts(contracts, stages),
    )


__all__ = ["describe_contracts"]
