"""Flow — typed-port event flow authoring builder."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    TypeVar,
    cast,
    get_type_hints,
    overload,
)

from pydantic import BaseModel

from ...application import Application
from ...artifacts import Artifact
from ...budget import Budget
from ...config import RunConfig
from ...consume import Consume, DuplicatePolicy
from ...expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationStageAck,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    check_waiver_renewal_policy,
)
from ...policy import RetryPolicy
from ...provenance import DERIVED_FROM, RelationRef
from ...resources import ResourcesSpec
from ...runtime import RunResult
from ...runtime.schedule import Stage, WakeMode
from ..annotations import Scope
from ..stage import FlowStage, _StageSpec
from .planning import (
    finish_target,
    input_seed_model,
    seed_model,
    start_spec,
    terminal_models,
    wake_for_spec,
)
from .ports import (
    AnyOfPort,
    InputPort,
    NodeHandle,
    Port,
    PortLike,
    _as_source_port,
    _JoinSpec,
    _union_parts,
)
from .registry import TypeRegistry
from .spec import (
    _annotation_model,
    _compatible_model,
    _NodeSpec,
    _port_model,
    _return_info,
    _validate_binding,
)

if TYPE_CHECKING:
    from ...contracts.report import ContractReport
    from ...contracts.wiring import ArtifactWiring, WiringReport
    from ...tracing import Tracer, TraceStoreProtocol
    from ...validate import ValidationReport
    from ..compiled import CompiledFlow
    from ..compiled import CompiledGroup as Group

T = TypeVar("T")
U = TypeVar("U", bound=BaseModel)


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

    def chain(
        self,
        source: PortLike,
        *steps: Callable[..., object] | NodeHandle[Any],
    ) -> NodeHandle[Any]:
        """Mount a linear chain starting from ``source``; return the last node.

        A step is a sync/async typed callable or an already mounted
        ``NodeHandle``. Each step's single compatible unbound input parameter is
        bound to the previous output port (the same type inference as
        ``flow.connect``), so a plain A -> B -> C sequence needs no explicit
        ``inputs=`` mapping. Pre-mount a node with ``flow.node(fn, inputs={...})``
        to attach extra inputs or options, then pass that handle as a step.

        This is wiring sugar only: every link wakes on the previous node's
        default ``created`` port, preserving normal reactive scheduling and
        provenance. Ambiguous or missing compatible parameters raise ``TypeError``
        rather than guessing.
        """
        if self._stages:
            raise ValueError(
                f"Flow {self.name!r} declares stages; add nodes with "
                "stage.node(...), stage.chain(...) or stage.fanout(...)"
            )
        return self._chain(source, *steps, stage=None)

    def fanout(
        self,
        source: PortLike,
        *steps: Callable[..., object] | NodeHandle[Any],
    ) -> tuple[NodeHandle[Any], ...]:
        """Mount independent consumers of one source; return handles in order.

        Each step is a sync/async typed callable or a pre-mounted
        ``NodeHandle``; its single compatible unbound input parameter is bound
        to ``source`` (the same type inference as ``flow.connect``), so one
        artifact can feed several branches without repeating ``inputs=``. A
        pre-mounted handle can carry extra inputs or options.

        This is wiring sugar only: all branches keep normal reactive
        scheduling/provenance on the source port. Ambiguous or missing matches
        raise ``TypeError`` and roll back nodes mounted in this call.
        """
        if self._stages:
            raise ValueError(
                f"Flow {self.name!r} declares stages; add nodes with "
                "stage.node(...), stage.chain(...) or stage.fanout(...)"
            )
        return self._fanout(source, *steps, stage=None)

    def _chain(
        self,
        source: PortLike,
        *steps: Callable[..., object] | NodeHandle[Any],
        stage: _StageSpec | None,
    ) -> NodeHandle[Any]:
        if not steps:
            raise ValueError(f"Flow {self.name!r}: Flow.chain needs at least one step")
        self._validate_auto_source(source, "chain")
        previous: PortLike = source
        last: NodeHandle[Any] | None = None
        nodes_before = len(self._nodes)
        stage_before = len(stage.nodes) if stage is not None else 0
        try:
            for step in steps:
                node = self._mount_auto_step(step, stage=stage, helper="chain")
                self._bind_auto_input(node.spec, previous, helper="chain")
                previous = node
                last = node
        except Exception:
            self._rollback_auto_nodes(nodes_before, stage, stage_before)
            raise
        assert last is not None
        return last

    def _fanout(
        self,
        source: PortLike,
        *steps: Callable[..., object] | NodeHandle[Any],
        stage: _StageSpec | None,
    ) -> tuple[NodeHandle[Any], ...]:
        if not steps:
            raise ValueError(f"Flow {self.name!r}: Flow.fanout needs at least one step")
        self._validate_auto_source(source, "fanout")
        nodes_before = len(self._nodes)
        stage_before = len(stage.nodes) if stage is not None else 0
        handles: list[NodeHandle[Any]] = []
        try:
            for step in steps:
                node = self._mount_auto_step(step, stage=stage, helper="fanout")
                self._bind_auto_input(node.spec, source, helper="fanout")
                handles.append(node)
        except Exception:
            self._rollback_auto_nodes(nodes_before, stage, stage_before)
            raise
        return tuple(handles)

    def _validate_auto_source(self, source: PortLike, helper: str) -> None:
        if not isinstance(source, (Port, NodeHandle, AnyOfPort)):
            raise TypeError(
                f"Flow {self.name!r}: Flow.{helper} source must be a port or NodeHandle"
            )
        if source.flow is not self:
            raise TypeError(
                f"Flow {self.name!r}: Flow.{helper} source belongs to another flow"
            )

    def _mount_auto_step(
        self,
        step: Callable[..., object] | NodeHandle[Any],
        *,
        stage: _StageSpec | None,
        helper: str,
    ) -> NodeHandle[Any]:
        if isinstance(step, NodeHandle):
            if step.flow is not self:
                raise TypeError(
                    f"Flow {self.name!r}: {helper} step {step.name!r} belongs to "
                    "another flow"
                )
            return step
        if callable(step):
            return self._add_node(step, stage=stage)
        raise TypeError(
            f"Flow {self.name!r}: {helper} steps must be callables or NodeHandles"
        )

    def _rollback_auto_nodes(
        self,
        nodes_before: int,
        stage: _StageSpec | None,
        stage_before: int,
    ) -> None:
        if len(self._nodes) > nodes_before:
            del self._nodes[nodes_before:]
            if stage is not None:
                del stage.nodes[stage_before:]
            self._touch()

    def _bind_auto_input(
        self,
        spec: _NodeSpec,
        source: PortLike,
        *,
        helper: str,
    ) -> None:
        matches: list[str] = []
        for param, annotation in spec.hints.items():
            if param in spec.bindings or param not in spec.signature.parameters:
                continue
            try:
                _validate_binding(self.name, spec.name, param, annotation, source)
            except TypeError:
                continue
            matches.append(param)
        if len(matches) == 1:
            self._bind_input(spec, matches[0], source)
            return
        names = ", ".join(matches) or "none"
        raise TypeError(
            f"Flow {self.name!r}: cannot auto-bind {helper} input to node "
            f"{spec.name!r}; matching unbound parameters: {names}; pre-mount a "
            "node with flow.node(..., inputs=...) or bind it with flow.connect(...)"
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
        return wake_for_spec(self, spec)

    def _terminal_models(self) -> tuple[type | str, ...]:
        return terminal_models(self)

    def _build_flow(self) -> CompiledFlow:
        if self._compiled is not None and self._compiled_revision == self._revision:
            return self._compiled
        from ..compiled import compile_flow

        compiled = compile_flow(self)
        self._compiled = compiled
        self._compiled_revision = self._revision
        return compiled

    def _start_spec(self) -> _NodeSpec | None:
        return start_spec(self)

    def _input_seed_model(self) -> type[BaseModel] | None:
        return input_seed_model(self)

    def _seed_model(self, start: _NodeSpec) -> type[BaseModel]:
        return seed_model(self, start)

    def _finish_target(self) -> tuple[type[BaseModel], _NodeSpec | None]:
        return finish_target(self)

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
