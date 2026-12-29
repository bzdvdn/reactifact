"""Flow compilation planning: wake specs, seeds, terminals and finish targets."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from ...consume import Consume, CorrelatedConsume
from ...events import EventType
from ...interrupt import PendingAction, PendingQuestion
from .ports import (
    NodeHandle,
    Port,
    _as_source_port,
    _JoinSpec,
    _port_condition,
    _ports_in,
    _union_parts,
)
from .spec import (
    _annotation_model,
    _event_types,
    _is_model_type,
    _NodeSpec,
)

if TYPE_CHECKING:
    from .core import Flow


def wake_for_spec(flow: Flow, spec: _NodeSpec) -> list[Consume] | None:
    consumes: list[Consume] = []
    join_ports: dict[int, tuple[_JoinSpec, list[Port[Any]]]] = {}
    for source in spec.bindings.values():
        for port in _ports_in(source):
            if port.event == "deleted":
                raise NotImplementedError(
                    "Flow prototype: deleted edges are typed, but the "
                    "execution adapter on the old reactive runtime does not "
                    "deliver deletion events yet"
                )
            if not port.trigger:
                continue
            if port.join is not None:
                entry = join_ports.setdefault(id(port.join), (port.join, []))
                entry[1].append(port)
                continue
            event_types = _event_types(port.event)
            condition = _port_condition(port)
            for model in _union_parts(port.base_model):
                if not isinstance(model, type) or not issubclass(model, BaseModel):
                    continue
                consumes.append(
                    Consume(
                        model,
                        condition=condition,
                        event_types=event_types,
                        debounce=port.debounced,
                        include_subclasses=port.include_subclasses,
                    )
                )
    for join_spec, ports in join_ports.values():
        require: list[type[BaseModel]] = []
        conditions: dict[type[BaseModel], Callable[[Any], bool]] = {}
        events: list[EventType] = []
        for port in ports:
            events.extend(_event_types(port.event))
            predicate = port.condition
            for model in _union_parts(port.base_model):
                if not isinstance(model, type) or not issubclass(model, BaseModel):
                    continue
                require.append(model)
                if predicate is not None:
                    conditions[model] = predicate
        if not require:
            continue
        consumes.append(
            CorrelatedConsume(
                key=join_spec.key,
                require=tuple(require),
                require_conditions=conditions or None,
                event_types=tuple(dict.fromkeys(events)),
                debounce=join_spec.debounce,
                on_duplicate=join_spec.on_duplicate,
            )
        )
    return consumes or None


def terminal_models(flow: Flow) -> tuple[type | str, ...]:
    """Terminal artifact types inferred from outputs and built-in effects."""
    models: list[type | str] = []
    for output in flow._outputs:
        for port in _ports_in(output):
            models.extend(_union_parts(port.base_model))
    for spec in flow._nodes:
        for model in spec.return_types:
            if model in (PendingAction, PendingQuestion):
                models.append(model)
    return tuple(dict.fromkeys(models))


def start_spec(flow: Flow) -> _NodeSpec | None:
    input_ids = {id(port) for port in flow._inputs}
    for spec in flow._nodes:
        for source in spec.bindings.values():
            if any(id(port) in input_ids for port in _ports_in(source)):
                return spec
    return flow._nodes[0] if flow._nodes else None


def input_seed_model(flow: Flow) -> type[BaseModel] | None:
    if flow._inputs:
        model = flow._inputs[0].base_model
        if isinstance(model, type) and issubclass(model, BaseModel):
            return model
    return None


def seed_model(flow: Flow, start: _NodeSpec) -> type[BaseModel]:
    seed = input_seed_model(flow)
    if seed is not None:
        return seed
    for source in start.bindings.values():
        for port in _ports_in(source):
            if port.is_input and _is_model_type(port.base_model):
                return port.base_model
    for annotation in start.hints.values():
        model = _annotation_model(annotation)
        if isinstance(model, type) and issubclass(model, BaseModel):
            return model
    raise TypeError(
        f"Flow {flow.name!r}: cannot infer seed model for "
        f"{start.name!r}; call flow.input(Model)"
    )


def finish_target(flow: Flow) -> tuple[type[BaseModel], _NodeSpec | None]:
    if not flow._outputs:
        if flow._nodes:
            spec = flow._nodes[-1]
            return spec.return_types[0], spec
        raise TypeError(f"Flow {flow.name!r}: no output port")
    last = flow._outputs[-1]
    if isinstance(last, NodeHandle):
        if not last.spec.return_types:
            raise TypeError(
                f"Flow {flow.name!r}: output node {last.name!r} has no "
                "artifact return type"
            )
        return last.spec.return_types[0], last.spec
    port = _as_source_port(last)
    if not isinstance(port, Port):
        raise TypeError(f"Flow {flow.name!r}: output port must come from a node")
    finish_model = port.base_model
    if not isinstance(finish_model, type) or not issubclass(finish_model, BaseModel):
        raise TypeError(
            f"Flow {flow.name!r}: output port must name a concrete model class"
        )
    return finish_model, port.node.spec if port.node is not None else None
