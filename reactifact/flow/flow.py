"""Flow — typed-port event flow.

This is the first cut of the explicit-port authoring model:

- nodes have typed input/output ports;
- ``branch``/``case`` selects one variant of a union result;
- ``any_of`` joins alternative ports;
- edges carry lifecycle events (``created``/``updated``/``changed``/``deleted``);
- types live in a per-flow registry;

Execution currently compiles onto the existing reactive runtime machinery.
That keeps provenance, replay, sessions, tracing and adapters working while
the scheduler is replaced underneath without changing the flow API.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import reduce
from operator import or_
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    TypeAlias,
    TypeGuard,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)

from pydantic import BaseModel

from .._group import Group
from .._pipeline import Pipeline
from .._step.annotations import Scope
from ..application import Application
from ..artifacts import Artifact
from ..budget import Budget
from ..config import RunConfig
from ..consume import Consume, CorrelatedConsume
from ..events import EventType
from ..interrupt import PendingAction, PendingQuestion
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationName
from ..resources import ResourcesSpec
from ..runtime import RunResult
from ..types import type_id_of
from .groups import NodeGroup
from .nodes import (
    BaseNode,
    build_node_step,
    infer_seed,
    make_human_bridge,
)

if TYPE_CHECKING:
    from ..contracts.report import ContractReport
    from ..contracts.wiring import ArtifactWiring, WiringReport
    from ..tracing import Tracer, TraceStoreProtocol
    from ..validate import ValidationReport

T = TypeVar("T")
U = TypeVar("U", bound=BaseModel)
EventKind: TypeAlias = Literal["created", "updated", "changed", "deleted"]


class DeletionEvent(Generic[T]):
    """Typed deletion notification carrying identity, not payload."""

    def __init__(
        self,
        artifact_id: str,
        *,
        artifact_type: str = "",
        version: int = 0,
        reason: str = "",
    ) -> None:
        self.artifact_id = artifact_id
        self.artifact_type = artifact_type
        self.version = version
        self.reason = reason

    def __repr__(self) -> str:
        return (
            f"DeletionEvent({self.artifact_id!r}, version={self.version}, "
            f"reason={self.reason!r})"
        )


@dataclass(frozen=True)
class TypeInfo:
    model: type[BaseModel]
    name: str
    type_id: str


class TypeRegistry:
    """Per-flow registry of artifact models used by nodes and ports."""

    def __init__(self) -> None:
        self._by_model: dict[type[BaseModel], TypeInfo] = {}

    def register(
        self,
        model: type[U],
        *,
        name: str | None = None,
        type_id: str | None = None,
    ) -> type[U]:
        if not isinstance(model, type) or not issubclass(model, BaseModel):
            raise TypeError(f"flow type must be a pydantic model, got {model!r}")
        existing = self._by_model.get(model)
        if existing is None:
            self._by_model[model] = TypeInfo(
                model=model,
                name=name or model.__name__,
                type_id=type_id or str(type_id_of(model)),
            )
        elif name is not None and existing.name != name:
            self._by_model[model] = replace(existing, name=name)
        return model

    def get(self, model: type[BaseModel]) -> TypeInfo | None:
        return self._by_model.get(model)

    def models(self) -> tuple[type[BaseModel], ...]:
        return tuple(self._by_model)

    def descriptions(self) -> tuple[TypeInfo, ...]:
        return tuple(self._by_model.values())


@dataclass(frozen=True)
class _JoinSpec:
    key: Callable[[Any], Any]
    debounce: bool = False


@dataclass(frozen=True)
class Port(Generic[T]):
    """Typed output/input port of a flow node."""

    flow: Flow = field(repr=False, compare=False)
    base_model: Any = field(repr=False)
    event: EventKind = "created"
    node: NodeHandle[Any] | None = field(default=None, repr=False, compare=False)
    trigger: bool = True
    name: str | None = None
    is_input: bool = False
    watch: bool = False
    condition: Callable[[Any], bool] | None = field(
        default=None, repr=False, compare=False
    )
    debounced: bool = False
    include_subclasses: bool = False
    join: _JoinSpec | None = field(default=None, repr=False, compare=False)

    @property
    def model(self) -> Any:
        if self.event != "deleted":
            return self.base_model
        base = self.base_model
        if isinstance(base, type):
            return DeletionEvent[base]  # type: ignore[valid-type]
        return DeletionEvent

    @property
    def created(self) -> Port[T]:
        return replace(self, event="created")

    @property
    def updated(self) -> Port[T]:
        return replace(self, event="updated")

    @property
    def changed(self) -> Port[T]:
        return replace(self, event="changed")

    @property
    def deleted(self) -> Port[DeletionEvent[T]]:
        port: Port[DeletionEvent[T]] = Port(
            self.flow,
            base_model=self.base_model,
            event="deleted",
            node=self.node,
            trigger=self.trigger,
            name=self.name,
            is_input=self.is_input,
            watch=self.watch,
            condition=self.condition,
            debounced=self.debounced,
            include_subclasses=self.include_subclasses,
            join=self.join,
        )
        return port

    def readonly(self) -> Port[T]:
        """Deliver the input without using this port as a wake trigger."""
        return replace(self, trigger=False)

    def where(self, predicate: Callable[[T], bool]) -> Port[T]:
        """Only wake on artifact data matching ``predicate``."""
        if self.condition is not None:
            previous = self.condition
            combined = lambda value, _p=previous, _q=predicate: (  # noqa: E731
                _p(value) and _q(value)
            )
            return replace(self, condition=combined)
        return replace(self, condition=predicate)

    def debounce(self) -> Port[T]:
        """Collapse multiple matching events in one generation into one wake."""
        return replace(self, debounced=True)

    def subclasses(self) -> Port[T]:
        """Also wake for subclasses of this port's artifact model."""
        return replace(self, include_subclasses=True)

    def case(self, model: type[U]) -> Port[U]:
        allowed = _union_parts(self.base_model)
        if allowed and model not in allowed:
            names = ", ".join(t.__name__ for t in allowed)
            raise TypeError(
                f"port returns {names}; cannot select case {model.__name__}"
            )
        port: Port[U] = Port(
            self.flow,
            base_model=model,
            event=self.event,
            node=self.node,
            trigger=self.trigger,
            name=self.name,
            is_input=self.is_input,
            watch=self.watch,
            condition=self.condition,
            debounced=self.debounced,
            include_subclasses=self.include_subclasses,
            join=self.join,
        )
        return port


@dataclass(frozen=True)
class InputPort(Generic[T]):
    node: NodeHandle[Any]
    model: Any
    param: str | None = None


class AnyOfPort(Generic[T]):
    """Fan-in port that wakes on any of the wrapped output ports."""

    def __init__(self, *ports: PortLike) -> None:
        if not ports:
            raise ValueError("any_of needs at least one port")
        self.ports = tuple(_as_source_port(port) for port in ports)

    @property
    def flow(self) -> Flow:
        return self.ports[0].flow

    def __repr__(self) -> str:
        return f"AnyOfPort({self.ports!r})"


PortLike: TypeAlias = "Port[Any] | NodeHandle[Any] | AnyOfPort[Any]"


class NodeHandle(Generic[T]):
    """Handle for a registered node and its typed output ports."""

    def __init__(self, spec: _NodeSpec) -> None:
        self.spec = spec

    @property
    def flow(self) -> Flow:
        return self.spec.flow

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def fn(self) -> Callable[..., Any]:
        return self.spec.fn

    @property
    def created(self) -> Port[T]:
        return Port(
            self.flow,
            base_model=self.spec.port_model,
            event="created",
            node=self,
            name=self.spec.name,
        )

    @property
    def updated(self) -> Port[T]:
        return self.created.updated

    @property
    def changed(self) -> Port[T]:
        return self.created.changed

    @property
    def deleted(self) -> Port[DeletionEvent[T]]:
        return self.created.deleted

    def readonly(self) -> Port[T]:
        return self.created.readonly()

    def in_(self, model: type[U], *, param: str | None = None) -> InputPort[U]:
        return InputPort(node=self, model=model, param=param)

    def case(self, model: type[U]) -> Port[U]:
        produced = (*self.spec.return_types, *self.spec.human_answers)
        if model not in produced:
            names = ", ".join(t.__name__ for t in produced) or "none"
            raise TypeError(
                f"node {self.name!r} returns {names}; cannot select {model.__name__}"
            )
        return Port(
            self.flow,
            base_model=model,
            event="created",
            node=self,
            name=f"{self.name}.{model.__name__}",
        )


@dataclass
class _NodeSpec:
    flow: Flow
    fn: Callable[..., Any]
    name: str
    hints: dict[str, Any]
    signature: inspect.Signature
    return_types: tuple[type[BaseModel], ...]
    human_answers: tuple[type[BaseModel], ...]
    port_model: Any
    bindings: dict[str, PortLike] = field(default_factory=dict)
    provenance: RelationName | str | bool | None = DERIVED_FROM
    scope: Scope | str | None = None
    priority: int | None = None
    concurrency_limit: int | None = None
    capabilities: Sequence[str] | None = None
    retry: RetryPolicy | None = None
    timeout: float | None = None


@dataclass
class _RecipeSpec:
    unit: Any
    source: Port[Any]
    output_type: type[BaseModel] | None
    name: str


class Flow:
    """Typed-port event flow prototype.

    The flow description is explicit: inputs, nodes, branches, any-of ports,
    recipe outputs and outputs. Connections are validated by concrete types;
    lifecycle event ports select created/updated/changed/deleted delivery.
    """

    def __init__(
        self,
        name: str = "flow",
        *,
        allow_cycles: bool | Sequence[type | str] = False,
    ) -> None:
        self.name = name
        self.allow_cycles = allow_cycles
        self.types = TypeRegistry()
        self._nodes: list[_NodeSpec] = []
        self._recipes: list[_RecipeSpec] = []
        self._inputs: list[Port[Any]] = []
        self._outputs: list[PortLike] = []

    # ------------------------------------------------------------------ types
    def register_type(
        self,
        model: type[U],
        *,
        name: str | None = None,
        type_id: str | None = None,
    ) -> type[U]:
        return self.types.register(model, name=name, type_id=type_id)

    # ------------------------------------------------------------------ ports
    def input(self, model: type[U], *, name: str | None = None) -> Port[U]:
        registered = self.types.register(model)
        port: Port[U] = Port(
            self,
            base_model=registered,
            event="created",
            name=name or model.__name__,
            is_input=True,
        )
        self._inputs.append(port)
        return port

    def watch(self, model: type[U], *, name: str | None = None) -> Port[U]:
        info = self.types.register(model)
        port: Port[U] = Port(
            self,
            base_model=info,
            event="created",
            name=name or f"watch:{model.__name__}",
            watch=True,
        )
        return port

    def any_of(self, *ports: PortLike) -> AnyOfPort[Any]:
        return AnyOfPort(*ports)

    @overload
    def join(
        self,
        first: Port[T],
        second: Port[U],
        /,
        *,
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
    ) -> tuple[Port[T], Port[U]]: ...

    @overload
    def join(
        self,
        *ports: Port[Any],
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
    ) -> tuple[Port[Any], ...]: ...

    def join(
        self,
        *ports: Port[Any],
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
    ) -> tuple[Port[Any], ...]:
        """Correlate trigger ports into one all-of wake group.

        Destructure the result and bind the ports as node inputs:

            order, policy = flow.join(order_port, policy_port,
                                      key=lambda data: data.order_id)

        The node wakes once for a key when every joined type is present; a
        complete group is debounced when ``debounce=True``.
        """
        if len(ports) < 2:
            raise ValueError("Flow.join needs at least two ports")
        spec = _JoinSpec(
            key=key or (lambda _data: None),
            debounce=debounce,
        )
        return tuple(replace(port, join=spec) for port in ports)

    # ------------------------------------------------------------------ nodes
    @overload
    def node(
        self,
        fn: Callable[..., U],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Artifact[U]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Awaitable[U]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Awaitable[Artifact[U]]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., object],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[Any]: ...

    def node(
        self,
        fn: Callable[..., object],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> NodeHandle[Any]:
        if self._find_node(fn) is not None:
            raise ValueError(f"Flow {self.name!r}: callable already registered")
        try:
            hints = get_type_hints(fn, include_extras=True)
        except Exception as exc:  # noqa: BLE001
            raise TypeError(f"cannot resolve annotations for {fn!r}: {exc}") from exc
        signature = inspect.signature(fn)
        return_annotation = hints.get("return", signature.return_annotation)
        info = _return_info(return_annotation)
        if info is None or not info.produces:
            raise TypeError(
                f"Flow.node: {fn!r} needs a typed artifact return annotation"
            )
        return_types = tuple(
            t for t in info.produces if isinstance(t, type) and issubclass(t, BaseModel)
        )
        human_answers = tuple(
            t
            for t in info.human_answers
            if isinstance(t, type) and issubclass(t, BaseModel)
        )
        for model in (*return_types, *human_answers):
            self.types.register(model)
        port_model = _port_model(return_types)
        node_name = name or str(getattr(fn, "__name__", None) or type(fn).__name__)
        spec = _NodeSpec(
            flow=self,
            fn=fn,
            name=node_name,
            hints=hints,
            signature=signature,
            return_types=return_types,
            human_answers=human_answers,
            port_model=port_model,
            provenance=provenance,
            scope=scope,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
            retry=retry,
            timeout=timeout,
        )
        self._nodes.append(spec)
        if inputs:
            for param, source in inputs.items():
                self._bind_input(spec, param, source)
        return NodeHandle(spec)

    def connect(
        self,
        source: PortLike,
        target: InputPort[Any],
        *,
        relate: RelationName | str | None = None,
    ) -> Flow:
        spec = target.node.spec
        param = target.param or self._resolve_param(spec, target.model)
        self._bind_input(spec, param, source)
        if relate is not None:
            # Prototype adapter: old Flow expresses provenance per node, so a
            # per-edge relation is applied as the target node's relation.
            spec.provenance = relate
        return self

    def branch(
        self,
        source: NodeHandle[T] | Port[T],
        *,
        cases: Mapping[str, type[BaseModel]],
    ) -> dict[str, Port[Any]]:
        port = _as_source_port(source)
        result: dict[str, Port[Any]] = {}
        for label, model in cases.items():
            result[label] = (
                port.case(model) if isinstance(port, Port) else source.case(model)
            )
        return result

    def recipe(
        self,
        recipe: Any,
        *,
        source: Port[Any],
        output: type[U],
        name: str | None = None,
    ) -> Port[U]:
        """Mount a reusable recipe fragment from ``source`` to ``output``."""
        return self._include_recipe(
            recipe,
            source=source,
            output_type=output,
            name=name,
        )

    def _include_recipe(
        self,
        unit: Any,
        *,
        source: Port[Any],
        output_type: type[U] | None = None,
        name: str | None = None,
    ) -> Port[U]:
        """Mount a legacy fragment recipe and expose its typed output port.

        Prototype adapter: recipes still provide ``flow_groups`` on the old
        engine; later they become real fragment builders with explicit ports.
        """
        self.types.register(source.base_model)
        if output_type is not None:
            self.types.register(output_type)
        recipe_name = name or getattr(unit, "name", None) or type(unit).__name__
        self._recipes.append(
            _RecipeSpec(
                unit=unit,
                source=source,
                output_type=output_type,
                name=str(recipe_name),
            )
        )
        model: Any = output_type if output_type is not None else source.base_model
        port: Port[U] = Port(
            self,
            base_model=model,
            event="created",
            name=f"{recipe_name}.out",
        )
        return port

    # ------------------------------------------------------------- compile/dsl
    def output(self, port: NodeHandle[Any] | Port[Any]) -> Flow:
        self._outputs.append(port)
        return self

    def _find_node(self, fn: Callable[..., Any]) -> _NodeSpec | None:
        for spec in self._nodes:
            if spec.fn is fn or (
                inspect.ismethod(fn)
                and inspect.ismethod(spec.fn)
                and fn.__self__ is spec.fn.__self__
                and fn.__func__ is spec.fn.__func__
            ):
                return spec
        return None

    def _resolve_param(self, spec: _NodeSpec, model: Any) -> str:
        matches: list[str] = []
        for name in spec.signature.parameters:
            if name not in spec.hints:
                continue
            ann = _annotation_model(spec.hints[name])
            if _compatible_model(model, ann):
                matches.append(name)
        if len(matches) == 1:
            return matches[0]
        names = ", ".join(matches) or "none"
        raise TypeError(
            f"Flow {self.name!r}: cannot resolve input port for node "
            f"{spec.name!r} and type {model!r}; matching parameters: {names}; "
            "pass param=..."
        )

    def _bind_input(self, spec: _NodeSpec, param: str, source: PortLike) -> None:
        if param not in spec.signature.parameters:
            raise TypeError(
                f"Flow {self.name!r}: node {spec.name!r} has no parameter {param!r}"
            )
        annotation = spec.hints.get(param, spec.signature.parameters[param].annotation)
        _validate_binding(self.name, spec.name, param, annotation, source)
        spec.bindings[param] = source

    def _wake_for_spec(self, spec: _NodeSpec) -> list[Consume] | None:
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
                    require=tuple(dict.fromkeys(require)),
                    require_conditions=conditions or None,
                    event_types=tuple(dict.fromkeys(events)),
                    debounce=join_spec.debounce,
                )
            )
        return consumes or None

    def _terminal_models(self) -> tuple[type | str, ...]:
        """Terminal artifact types inferred from outputs and built-in effects."""
        models: list[type | str] = []
        for output in self._outputs:
            for port in _ports_in(output):
                models.extend(_union_parts(port.base_model))
        for spec in self._nodes:
            for model in spec.return_types:
                if model in (PendingAction, PendingQuestion):
                    models.append(model)
        if self._recipes:
            # Recipes such as HITL tool agents pause on pending interactions;
            # those are terminal states from the flow's point of view.
            models.extend((PendingAction, PendingQuestion))
        return tuple(dict.fromkeys(models))

    def _build_flow(self) -> Pipeline:
        extra_seeds: list[type | str] = []
        for input_port in self._inputs:
            extra_seeds.extend(_union_parts(input_port.base_model))
        pipeline = Pipeline(
            name=self.name,
            allow_cycles=self.allow_cycles,
            extra_seed_types=tuple(dict.fromkeys(extra_seeds)),
            extra_terminal_types=self._terminal_models(),
        )
        registered = 0

        def register_bridges(
            step: BaseNode,
            group_name: str,
        ) -> None:
            nonlocal registered
            marker_base = f"{self.name}:{group_name}:{registered}"
            registered += 1
            step._human_marker_base = marker_base
            for index, answer_type in enumerate(getattr(step, "_human_answers", ())):
                consume, bridge = make_human_bridge(step, answer_type, index=index)
                pipeline.on(
                    [consume],
                    bridge,
                    name=f"{group_name}:human:{answer_type.__name__}:{index}",
                )

        for spec in self._nodes:
            wake = self._wake_for_spec(spec)
            _wrapped, node_step, gates = build_node_step(
                spec.fn,
                provenance=spec.provenance,
                scope=spec.scope,
            )
            triggers = list(wake) if wake is not None else list(gates)
            group = pipeline.on(
                triggers,
                node_step,
                name=spec.name,
                retry=spec.retry,
                timeout=spec.timeout,
                priority=spec.priority,
                concurrency_limit=spec.concurrency_limit,
                capabilities=spec.capabilities,
            )
            if not isinstance(group, Group):
                raise TypeError(
                    f"Flow {self.name!r}: expected one group for node {spec.name!r}"
                )
            register_bridges(node_step, group.name)

        mounted_steps: list[BaseNode] = []

        def mount_group(group: Group) -> None:
            if not isinstance(group, Group):
                raise TypeError(
                    "recipe flow_groups() must return NodeGroup/BaseNode objects, "
                    f"got {type(group).__name__}"
                )
            pipeline.mount(group)
            for step in group.steps or ():
                if not isinstance(step, BaseNode):
                    raise TypeError(
                        "NodeGroup members must be BaseNode instances, "
                        f"got {type(step).__name__}"
                    )
                register_bridges(step, group.name)
                mounted_steps.append(step)

        def mount_unit(unit: Any, *, name: str | None = None, on: Any = None) -> None:
            provider = getattr(unit, "flow_groups", None)
            if callable(provider):
                provider_name = name or str(getattr(unit, "name", "recipe"))
                if on is not None:
                    try:
                        groups = list(provider(name=provider_name, consumes=on))
                    except TypeError:
                        groups = list(provider(name=provider_name))
                else:
                    groups = list(provider(name=provider_name))
            elif isinstance(unit, BaseNode):
                groups = [
                    NodeGroup(
                        nodes=[unit],
                        on=on if on is not None else list(unit.gate_specs() or ()),
                        name=name or f"{unit.name}_group",
                    )
                ]
            elif isinstance(unit, NodeGroup):
                groups = [unit]
            elif isinstance(unit, (list, tuple)):
                for item in unit:
                    mount_unit(item, name=name, on=on)
                return
            else:
                raise TypeError(
                    "Flow.recipe expects a BaseNode, NodeGroup, recipe with "
                    f"flow_groups(), or a sequence; got {type(unit).__name__}"
                )
            for raw_group in groups:
                if isinstance(raw_group, BaseNode):
                    group: Group = NodeGroup(
                        nodes=[raw_group],
                        on=list(raw_group.gate_specs() or ()),
                        name=f"{raw_group.name}_group",
                    )
                else:
                    group = raw_group
                mount_group(group)

        for recipe in self._recipes:
            source = recipe.source
            if source.event == "deleted":
                raise NotImplementedError(
                    "Flow prototype: deleted recipe inputs are not wired "
                    "on the old reactive runtime yet"
                )
            condition = _port_condition(source)
            wake = [
                Consume(
                    model,
                    condition=condition,
                    event_types=_event_types(source.event),
                    debounce=source.debounced,
                )
                for model in _union_parts(source.base_model)
                if isinstance(model, type) and issubclass(model, BaseModel)
            ]
            mount_unit(recipe.unit, name=recipe.name, on=wake)

        start_spec = self._start_spec()
        if start_spec is not None:
            pipeline.seed_type = self._seed_model(start_spec)
        elif mounted_steps:
            seed = self._input_seed_model()
            pipeline.seed_type = (
                seed if seed is not None else infer_seed(mounted_steps[0])
            )
        else:
            raise TypeError(f"Flow {self.name!r}: no nodes to start")

        answer_model, finish_spec = self._finish_target()
        if finish_spec is None:
            finish_step = next(
                (
                    step
                    for step in reversed(mounted_steps)
                    if answer_model in (step.produces or ())
                ),
                None,
            )
            if finish_step is None:
                raise TypeError(
                    f"Flow {self.name!r}: no node produces output "
                    f"{answer_model.__name__}"
                )
        pipeline.answer_type = answer_model
        pipeline._wiring_cache = None
        return pipeline

    def _start_spec(self) -> _NodeSpec | None:
        input_ids = {id(port) for port in self._inputs}
        for spec in self._nodes:
            for source in spec.bindings.values():
                if any(id(port) in input_ids for port in _ports_in(source)):
                    return spec
        if any(
            any(id(port) in input_ids for port in _ports_in(recipe.source))
            for recipe in self._recipes
        ):
            return None
        return self._nodes[0] if self._nodes else None

    def _input_seed_model(self) -> type[BaseModel] | None:
        if self._inputs:
            model = self._inputs[0].base_model
            if isinstance(model, type) and issubclass(model, BaseModel):
                return model
        return None

    def _seed_model(self, start: _NodeSpec) -> type[BaseModel]:
        seed = self._input_seed_model()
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
            f"Flow {self.name!r}: cannot infer seed model for "
            f"{start.name!r}; call flow.input(Model)"
        )

    def _finish_target(self) -> tuple[type[BaseModel], _NodeSpec | None]:
        if not self._outputs:
            if self._nodes:
                spec = self._nodes[-1]
                return spec.return_types[0], spec
            raise TypeError(f"Flow {self.name!r}: no output port")
        last = self._outputs[-1]
        if isinstance(last, NodeHandle):
            if not last.spec.return_types:
                raise TypeError(
                    f"Flow {self.name!r}: output node {last.name!r} has no "
                    "artifact return type"
                )
            return last.spec.return_types[0], last.spec
        port = _as_source_port(last)
        if not isinstance(port, Port):
            raise TypeError(f"Flow {self.name!r}: output port must come from a node")
        finish_model = port.base_model
        if not isinstance(finish_model, type) or not issubclass(
            finish_model, BaseModel
        ):
            raise TypeError(
                f"Flow {self.name!r}: output port must name a concrete model class"
            )
        return finish_model, port.node.spec if port.node is not None else None

    # ------------------------------------------------------------- delegation
    @property
    def groups(self) -> list[Group]:
        return self._build_flow().groups

    @property
    def pipeline(self) -> Pipeline:
        return self._build_flow()

    @property
    def seed_type(self) -> type[BaseModel] | None:
        return self._build_flow().seed_type

    @property
    def seed_field(self) -> str:
        return self._build_flow().seed_field

    @property
    def answer_type(self) -> type[BaseModel] | None:
        return self._build_flow().answer_type

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        return self._build_flow().seed_types

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        return self._build_flow().terminal_types

    def _require_endpoints(self) -> None:
        self._build_flow()

    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
        allow_cycles: bool | Sequence[type | str] | None = None,
    ) -> ValidationReport:
        return self._build_flow().validate(
            budget=budget,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
            resource_types=resource_types,
            allow_cycles=allow_cycles,
        )

    def wiring(self, *, validate: bool = True) -> WiringReport:
        return self._build_flow().wiring(validate=validate)

    def describe(self) -> ContractReport:
        return self._build_flow().describe()

    def mermaid(self, *, with_stages: bool = True) -> str:
        return self._build_flow().mermaid(with_stages=with_stages)

    def artifacts(self) -> tuple[ArtifactWiring, ...]:
        return self._build_flow().artifacts()

    def compile(
        self,
        *,
        config: RunConfig | None = None,
        resources: ResourcesSpec = None,
        budget: Budget | None = None,
        tracer: Tracer | None = None,
        traces: bool | str | Path | TraceStoreProtocol | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> Application:
        self._require_endpoints()
        base = config or RunConfig()
        if resources is not None:
            base = replace(base, resources=resources)
        if budget is not None:
            base = replace(base, budget=budget)
        if tracer is not None:
            base = replace(base, tracer=tracer)
        if traces is not None:
            base = replace(base, traces=traces)
        return Application(
            self._build_flow(),
            base,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )

    def run(
        self,
        seed: BaseModel | Artifact[Any],
        *,
        config: RunConfig | None = None,
        resources: ResourcesSpec = None,
        budget: Budget | None = None,
        tracer: Tracer | None = None,
        traces: bool | str | Path | TraceStoreProtocol | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
        max_iterations: int = 100,
        request: Mapping[str, object] | None = None,
        invocation: Any | None = None,
        tick: int | None = None,
    ) -> RunResult:
        app = self.compile(
            config=config,
            resources=resources,
            budget=budget,
            tracer=tracer,
            traces=traces,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )
        return app.run(
            seed,
            max_iterations=max_iterations,
            request=request,
            invocation=invocation,
            tick=tick,
        )

    async def arun(
        self,
        seed: BaseModel | Artifact[Any],
        *,
        config: RunConfig | None = None,
        resources: ResourcesSpec = None,
        budget: Budget | None = None,
        tracer: Tracer | None = None,
        traces: bool | str | Path | TraceStoreProtocol | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
        max_iterations: int = 100,
        request: Mapping[str, object] | None = None,
        invocation: Any | None = None,
        tick: int | None = None,
    ) -> RunResult:
        app = self.compile(
            config=config,
            resources=resources,
            budget=budget,
            tracer=tracer,
            traces=traces,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )
        return await app.arun(
            seed,
            max_iterations=max_iterations,
            request=request,
            invocation=invocation,
            tick=tick,
        )


# ----------------------------------------------------------------- helpers


def _is_model_type(value: object) -> TypeGuard[type[BaseModel]]:
    return isinstance(value, type) and issubclass(value, BaseModel)


def _port_condition(port: Port[Any]) -> Callable[[Artifact[Any]], bool] | None:
    predicate = port.condition
    if predicate is None:
        return None
    return lambda artifact: predicate(artifact.data)


def _ports_in(source: PortLike) -> tuple[Port[Any], ...]:
    if isinstance(source, AnyOfPort):
        out: list[Port[Any]] = []
        for item in source.ports:
            out.extend(_ports_in(item))
        return tuple(out)
    port = _as_source_port(source)
    return (port,) if isinstance(port, Port) else ()


def _as_source_port(source: PortLike) -> Port[Any] | NodeHandle[Any]:
    if isinstance(source, AnyOfPort):
        raise TypeError("AnyOfPort cannot be used where a single port is required")
    if isinstance(source, NodeHandle):
        return source.created
    return source


def _union_parts(model: Any) -> tuple[type[Any], ...]:
    if model is None:
        return ()
    origin = get_origin(model)
    if origin in (types.UnionType, Union):
        result: list[type[Any]] = []
        for part in get_args(model):
            if part is type(None):
                continue
            if isinstance(part, type):
                result.append(part)
            else:
                result.extend(_union_parts(part))
        return tuple(dict.fromkeys(result))
    if isinstance(model, type):
        return (model,)
    return ()


def _port_model(return_types: tuple[type[BaseModel], ...]) -> Any:
    if len(return_types) == 1:
        return return_types[0]
    if not return_types:
        return None
    return reduce(or_, return_types)


def _annotation_model(annotation: Any) -> Any:
    while (
        get_origin(annotation) is not None
        and get_origin(annotation).__name__ == "Annotated"
    ):  # noqa: E501
        from typing import get_args as _ga

        annotation = _ga(annotation)[0]
    origin = get_origin(annotation)
    if origin in (types.UnionType, Union):
        parts = [p for p in get_args(annotation) if p is not type(None)]
        if len(parts) == 1:
            return _annotation_model(parts[0])
        return annotation
    if origin is Artifact:
        args = get_args(annotation)
        return _annotation_model(args[0]) if args else Any
    if origin is list:
        args = get_args(annotation)
        return _annotation_model(args[0]) if args else Any
    return annotation


def _compatible_model(source_model: Any, target_annotation: Any) -> bool:
    target = target_annotation
    if target is None or target is Any:
        return True
    if get_origin(target) is DeletionEvent or (
        isinstance(target, type) and issubclass(target, DeletionEvent)
    ):
        target_parts = get_args(target)
        return get_origin(source_model) is DeletionEvent and (
            not target_parts
            or (
                len(target_parts) == 1
                and _compatible_model(get_args(source_model)[0], target_parts[0])
            )
        )
    # deleted source can only bind to a DeletionEvent annotation
    if get_origin(source_model) is DeletionEvent:
        return False
    target_inner = _annotation_model(target)
    target_parts = _union_parts(target_inner)
    if not target_parts:
        return False
    source_parts = _union_parts(_annotation_model(source_model))
    if not source_parts:
        return False
    return all(
        any(issubclass(src, tgt) for tgt in target_parts) for src in source_parts
    )


def _validate_binding(
    flow_name: str,
    node_name: str,
    param: str,
    annotation: Any,
    source: PortLike,
) -> None:
    if isinstance(source, AnyOfPort):
        for port in source.ports:
            _validate_binding(flow_name, node_name, param, annotation, port)
        return
    port = _as_source_port(source)
    if isinstance(port, NodeHandle):
        port = port.created
    if port is None:
        return
    source_model = port.model
    # If target is Artifact[...] or model, check the payload type.
    target = annotation
    if get_origin(target) is list:
        # collection input: each artifact still has the element model
        target = get_args(target)[0]
    if not _compatible_model(source_model, target):
        raise TypeError(
            f"Flow {flow_name!r}: cannot connect {port.name or 'port'} "
            f"({source_model!r}) to {node_name}.{param} ({annotation!r})"
        )


def _event_types(event: EventKind) -> tuple[EventType, ...]:
    if event == "created":
        return (EventType.ARTIFACT_CREATED,)
    if event == "updated":
        return (EventType.ARTIFACT_UPDATED,)
    if event == "changed":
        return (EventType.ARTIFACT_CREATED, EventType.ARTIFACT_UPDATED)
    if event == "deleted":
        return (EventType.ARTIFACT_DELETED,)
    raise ValueError(f"unknown event kind {event!r}")


def _return_info(annotation: Any) -> Any:
    from .nodes import _return_info as old_return_info

    return old_return_info(annotation)


__all__ = [
    "AnyOfPort",
    "DeletionEvent",
    "InputPort",
    "NodeHandle",
    "Port",
    "TypeInfo",
    "TypeRegistry",
    "Flow",
]
