"""Flow — typed-port event flow.

This is the first cut of the explicit-port authoring model:

- nodes have typed input/output ports;
- ``branch``/``case`` selects one variant of a union result;
- ``any_of`` joins alternative ports;
- edges carry lifecycle events (``created``/``updated``/``changed``/``deleted``);
- types live in a per-flow registry;

Execution is handled by the native compiled scheduler in ``flow.compiled``:
nodes resolve typed inputs directly from artifacts/context and write typed
results into the runtime's atomic effect slot, preserving provenance, replay,
sessions, tracing and adapters.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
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
    cast,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)

from pydantic import BaseModel

from ..application import Application
from ..artifacts import Artifact
from ..budget import Budget
from ..config import RunConfig
from ..consume import Consume, CorrelatedConsume, DuplicatePolicy
from ..events import EventType
from ..expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationStageAck,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    check_waiver_renewal_policy,
)
from ..interrupt import PendingAction, PendingQuestion
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationRef
from ..resources import ResourcesSpec
from ..runtime import RunResult
from ..runtime.schedule import Stage, WakeMode
from ..types import type_id_of
from .annotations import Scope
from .stage import FlowStage, _StageSpec

if TYPE_CHECKING:
    from ..contracts.report import ContractReport
    from ..contracts.wiring import ArtifactWiring, WiringReport
    from ..tracing import Tracer, TraceStoreProtocol
    from ..validate import ValidationReport
    from .compiled import CompiledFlow
    from .compiled import CompiledGroup as Group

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
    on_duplicate: DuplicatePolicy = "error"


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
    provenance: RelationRef | bool | None = DERIVED_FROM
    scope: Scope | str | None = None
    priority: int | None = None
    concurrency_limit: int | None = None
    capabilities: Sequence[str] | None = None
    retry: RetryPolicy | None = None
    timeout: float | None = None
    expectations: tuple[Expectation, ...] = ()
    aggregate_expectations: tuple[AggregateExpectation, ...] = ()
    on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK
    quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore"
    stage: str = ""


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
        waiver_policy: ExpectationWaiverPolicy | None = None,
    ) -> None:
        self.name = name
        self.allow_cycles = allow_cycles
        self._waiver_policy = waiver_policy or ExpectationWaiverPolicy()
        self.types = TypeRegistry()
        self._nodes: list[_NodeSpec] = []
        self._inputs: list[Port[Any]] = []
        self._outputs: list[PortLike] = []
        self._stages: list[_StageSpec] = []
        self._active_stage: FlowStage | None = None
        self._revision = 0
        self._compiled_revision = -1
        self._compiled: CompiledFlow | None = None
        self._expectation_waivers: list[ExpectationWaiver] = []
        self._stage_acks: list[ExpectationStageAck] = []

    def _touch(self) -> None:
        self._revision += 1
        self._compiled_revision = -1
        self._compiled = None

    # ------------------------------------------------------------------ types
    def register_type(
        self,
        model: type[U],
        *,
        name: str | None = None,
        type_id: str | None = None,
    ) -> type[U]:
        self._touch()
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
        self._touch()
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
        self._touch()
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
        on_duplicate: DuplicatePolicy = "error",
    ) -> tuple[Port[T], Port[U]]: ...

    @overload
    def join(
        self,
        *ports: Port[Any],
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
        on_duplicate: DuplicatePolicy = "error",
    ) -> tuple[Port[Any], ...]: ...

    def join(
        self,
        *ports: Port[Any],
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
        on_duplicate: DuplicatePolicy = "error",
    ) -> tuple[Port[Any], ...]:
        """Correlate trigger ports into one all-of wake group.

        Destructure the result and bind the ports as node inputs:

            order, policy = flow.join(order_port, policy_port,
                                      key=lambda data: data.order_id)

        The node wakes once for a key when every joined type is present; a
        complete group is debounced when ``debounce=True``.

        A type-keyed join requires each artifact type at most once; listing the
        same type twice is rejected (use distinct wrapper models or a
        predicate). If two same-type artifacts with distinct ids share a key at
        runtime, the default `on_duplicate="error"` raises
        `AmbiguousJoinError`; opt into `LatestBy(...)` or a selector policy only
        when deterministic precedence is an explicit business rule.
        """
        if len(ports) < 2:
            raise ValueError("Flow.join needs at least two ports")
        seen: dict[type[BaseModel], str] = {}
        for port in ports:
            for model in _union_parts(port.base_model):
                if not isinstance(model, type) or not issubclass(model, BaseModel):
                    continue
                if model in seen:
                    raise TypeError(
                        f"Flow {self.name!r}: flow.join groups artifact type "
                        f"{model.__name__!r} more than once; a type-keyed join "
                        "cannot distinguish two same-type ports. Use distinct "
                        "wrapper models or a predicate instead."
                    )
                seen[model] = port.name or model.__name__
        if not (on_duplicate in ("error", "latest") or callable(on_duplicate)):
            raise TypeError(
                "Flow.join on_duplicate must be 'error', 'latest', LatestBy "
                "or a selector callable"
            )
        spec = _JoinSpec(
            key=key or (lambda _data: None),
            debounce=debounce,
            on_duplicate=on_duplicate,
        )
        return tuple(replace(port, join=spec) for port in ports)

    def stage(
        self,
        name: str,
        *,
        reopen: bool = False,
        wake: WakeMode = "turn",
    ) -> FlowStage:
        """Open a named execution stage; nodes are added through the returned handle."""
        if not name:
            raise ValueError("Flow.stage name must be a non-empty string")
        if wake not in ("turn", "context", "events"):
            raise ValueError("Flow.stage wake must be 'turn', 'context' or 'events'")
        if self._active_stage is not None:
            raise ValueError("Flow.stage cannot be nested")
        if any(stage.name == name for stage in self._stages):
            raise ValueError(
                f"Flow {self.name!r}: stage {name!r} is used more than once"
            )
        if self._nodes and not self._stages:
            raise ValueError(
                f"Flow {self.name!r} already has flat nodes; declare stages from the start"
            )
        spec = _StageSpec(name=name, reopen=reopen, wake=wake)
        self._stages.append(spec)
        self._touch()
        return FlowStage(self, spec)

    # ------------------------------------------------------------------ nodes
    @overload
    def node(
        self,
        fn: Callable[..., U],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Artifact[U]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Awaitable[U]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., Awaitable[Artifact[U]]],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[U]: ...

    @overload
    def node(
        self,
        fn: Callable[..., object],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[Any]: ...

    def node(
        self,
        fn: Callable[..., object],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
    ) -> NodeHandle[Any]:
        if self._stages:
            raise ValueError(
                f"Flow {self.name!r} declares stages; add nodes with "
                "stage.node(...) or pass the stage handle to recipes"
            )
        return self._add_node(
            fn,
            name=name,
            inputs=inputs,
            provenance=provenance,
            scope=scope,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
            retry=retry,
            timeout=timeout,
            expectations=tuple(expectations or ()),
            aggregate_expectations=tuple(aggregate_expectations or ()),
            on_expectation_violation=ExpectationAction(on_expectation_violation),
            quarantine_policy=quarantine_policy,
            stage=None,
        )

    def _add_node(
        self,
        fn: Callable[..., object],
        *,
        name: str | None = None,
        inputs: Mapping[str, PortLike] | None = None,
        provenance: RelationRef | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        expectations: Sequence[Expectation] | None = None,
        aggregate_expectations: Sequence[AggregateExpectation] | None = None,
        on_expectation_violation: ExpectationAction = ExpectationAction.BLOCK,
        quarantine_policy: Literal["ignore", "skip", "propagate"] = "ignore",
        stage: _StageSpec | None = None,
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
            expectations=tuple(expectations or ()),
            aggregate_expectations=tuple(aggregate_expectations or ()),
            on_expectation_violation=ExpectationAction(on_expectation_violation),
            quarantine_policy=quarantine_policy,
            stage=stage.name if stage is not None else "",
        )
        self._nodes.append(spec)
        if stage is not None:
            stage.nodes.append(spec)
        if inputs:
            for param, source in inputs.items():
                self._bind_input(spec, param, source)
        self._touch()
        return NodeHandle(spec)

    def connect(
        self,
        source: PortLike,
        target: InputPort[Any],
        *,
        relate: RelationRef | None = None,
    ) -> Flow:
        spec = target.node.spec
        param = target.param or self._resolve_param(spec, target.model)
        self._bind_input(spec, param, source)
        if relate is not None:
            # Prototype adapter: old Flow expresses provenance per node, so a
            # per-edge relation is applied as the target node's relation.
            spec.provenance = relate
        self._touch()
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

    # ------------------------------------------------------------- compile/dsl
    def output(self, port: NodeHandle[Any] | Port[Any]) -> Flow:
        self._outputs.append(port)
        self._touch()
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
                    require=tuple(require),
                    require_conditions=conditions or None,
                    event_types=tuple(dict.fromkeys(events)),
                    debounce=join_spec.debounce,
                    on_duplicate=join_spec.on_duplicate,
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
        return tuple(dict.fromkeys(models))

    def _build_flow(self) -> CompiledFlow:
        if self._compiled is not None and self._compiled_revision == self._revision:
            return self._compiled
        from .compiled import compile_flow

        compiled = compile_flow(self)
        self._compiled = compiled
        self._compiled_revision = self._revision
        return compiled

    def _start_spec(self) -> _NodeSpec | None:
        input_ids = {id(port) for port in self._inputs}
        for spec in self._nodes:
            for source in spec.bindings.values():
                if any(id(port) in input_ids for port in _ports_in(source)):
                    return spec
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
    def pipeline(self) -> CompiledFlow:
        return self._build_flow()

    @property
    def stages(self) -> tuple[Stage, ...]:
        return self._build_flow().stages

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
        result = self._build_flow().validate(
            budget=budget,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
            resource_types=resource_types,
            allow_cycles=allow_cycles,
        )
        return cast("ValidationReport", result)

    def wiring(self, *, validate: bool = True) -> WiringReport:
        return cast("WiringReport", self._build_flow().wiring(validate=validate))

    def describe(self) -> ContractReport:
        return cast("ContractReport", self._build_flow().describe())

    def mermaid(self, *, with_stages: bool = True) -> str:
        return self._build_flow().mermaid(with_stages=with_stages)

    def artifacts(self) -> tuple[ArtifactWiring, ...]:
        return self._build_flow().artifacts()

    def expectation_manifest(self) -> ExpectationManifest:
        """Content-addressed pre-registration of this flow's expectations."""
        return self._build_flow().expectation_manifest

    def waive_expectation(
        self,
        expectation_id: str,
        consumer: str,
        *,
        reason: str,
        actor: str,
        expires_at: datetime | None = None,
        indefinite: bool = False,
        id: str | None = None,
        renewed_from: str = "",
    ) -> ExpectationWaiver:
        """Append an explicit waiver record for one expectation/consumer pair.

        Waivers are immutable records: renewing creates a new record (optionally
        linking `renewed_from`) rather than editing an existing one. Pass
        `indefinite=True` or an `expires_at`; an expired record stays visible in
        validation/describe and re-enables the diagnostic as `waiver_expired`.
        """
        existing_ids = {waiver.id for waiver in self._expectation_waivers}
        waiver_id = id or (
            f"waiver:{expectation_id}:{consumer}:{len(self._expectation_waivers) + 1}"
        )
        if waiver_id in existing_ids:
            raise ValueError(f"duplicate expectation waiver id {waiver_id!r}")
        check_waiver_renewal_policy(
            self._expectation_waivers,
            expectation_id=expectation_id,
            consumer=consumer,
            actor=actor,
            policy=self._waiver_policy,
        )
        waiver = ExpectationWaiver(
            id=waiver_id,
            expectation_id=expectation_id,
            consumer=consumer,
            reason=reason,
            actor=actor,
            expires_at=expires_at,
            indefinite=indefinite,
            renewed_from=renewed_from,
        )
        self._expectation_waivers.append(waiver)
        self._touch()
        return waiver

    def expectation_waivers(self) -> tuple[ExpectationWaiver, ...]:
        """Explicit expectation waivers attached to this flow."""
        return tuple(self._expectation_waivers)

    def waiver_policy(self) -> ExpectationWaiverPolicy:
        """Renewal policy applied to expectation waivers on this flow."""
        return self._waiver_policy

    def _find_expectation(
        self, expectation_id: str
    ) -> Expectation | AggregateExpectation | None:
        for spec in self._nodes:
            for expectation in spec.expectations:
                if expectation.id == expectation_id:
                    return expectation
            for aggregate_expectation in spec.aggregate_expectations:
                if aggregate_expectation.id == expectation_id:
                    return aggregate_expectation
        return None

    def acknowledge_stage_promotion(
        self,
        expectation_id: str,
        *,
        actor: str,
        reason: str,
        expires_at: datetime | None = None,
        indefinite: bool = False,
        acknowledged_at: datetime | None = None,
        id: str | None = None,
        renewed_from: str = "",
    ) -> ExpectationStageAck:
        """Append a scoped acknowledgment of one stage-promotion notice.

        The ack is bound to the exact expectation config digest and
        `warn_until`, and suppresses only the `expectation_stage_promoted`
        notification issue; the gate's effective `error` severity is unchanged.
        It requires `expires_at` or explicit `indefinite=True`; renewals append a
        new record.
        """
        expectation = self._find_expectation(expectation_id)
        if expectation is None:
            raise ValueError(f"unknown expectation id {expectation_id!r}")
        if expectation.severity != "warning" or expectation.warn_until is None:
            raise ValueError(
                f"expectation {expectation_id!r} has no warning stage promotion to acknowledge"
            )
        existing_ids = {ack.id for ack in self._stage_acks}
        ack_id = id or (f"stage-ack:{expectation_id}:{len(self._stage_acks) + 1}")
        if ack_id in existing_ids:
            raise ValueError(f"duplicate stage acknowledgment id {ack_id!r}")
        ack = ExpectationStageAck(
            id=ack_id,
            expectation_id=expectation_id,
            config_sha256=expectation.config_digest(),
            warn_until=expectation.warn_until,
            actor=actor,
            reason=reason,
            acknowledged_at=acknowledged_at or datetime.now(UTC),
            expires_at=expires_at,
            indefinite=indefinite,
            renewed_from=renewed_from,
        )
        self._stage_acks.append(ack)
        self._touch()
        return ack

    def expectation_stage_acks(self) -> tuple[ExpectationStageAck, ...]:
        """Scoped acknowledgments of expectation stage promotions."""
        return tuple(self._stage_acks)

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
    from .compiled import _return_info as compiled_return_info

    return compiled_return_info(annotation)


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
