"""Flow — the node-first authoring surface.

A `Flow` is the new, single authoring object replacing the old
`Pipeline`/`Step`/`Group` public vocabulary:

- nodes are plain typed callables registered with ``flow.node(fn, ...)`` or
  ``@flow.node``;
- connected artifacts are derived from typed inputs/outputs and ``Select``;
- results are typed primitives: ``Model``, ``Artifact[T]``, ``Linked[T]``,
  ``Human[T]``, ``Outbox[T]``, ``Deleted[T]``;
- ``flow.start(...)`` / ``flow.finish(...)`` infer the input/output contracts;
- ``flow.node_group(...)`` groups several nodes under one wake contract,
  policy and atomic commit;
- ``flow.compile(...)`` builds the runnable application boundary.

The implementation compiles onto the runtime/Group/Step machinery internally;
user-facing authoring is expressed only through `Flow`, `BaseNode`,
`NodeGroup` and typed result primitives.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Protocol,
    TypeAlias,
    TypeVar,
    cast,
    overload,
)

from pydantic import BaseModel

from .._group import Group
from .._pipeline import Pipeline
from .._pipeline.schedule import WakeMode
from .._step.annotations import Scope
from ..application import Application
from ..artifacts import Artifact
from ..budget import Budget
from ..config import RunConfig
from ..consume import Consume
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationName
from ..resources import ResourcesSpec
from ..runtime import RunResult
from .groups import NodeGroup
from .nodes import (
    BaseNode,
    build_node_step,
    callable_key,
    infer_answer,
    infer_seed,
    make_human_bridge,
)
from .types import BranchCase, NodeCallable, ParamSelects, WakeSpec

if TYPE_CHECKING:
    from .._pipeline.wiring import _StageScope
    from ..contracts.report import ContractReport
    from ..contracts.wiring import ArtifactWiring, WiringReport
    from ..invocation import Invocation
    from ..tracing import Tracer, TraceStoreProtocol
    from ..validate import ValidationReport

_F = TypeVar("_F", bound=NodeCallable)
_M = TypeVar("_M", bound=BaseModel)

NodeRef: TypeAlias = NodeCallable | BaseNode


class FlowFragment(Protocol):
    """A reusable recipe exposing ``flow_groups()`` (NodeGroups/BaseNodes)."""

    flow_groups: Callable[..., Sequence[BaseNode | NodeGroup]]


FlowInclude: TypeAlias = NodeRef | NodeGroup | FlowFragment
IncludeTarget: TypeAlias = FlowInclude | Sequence[FlowInclude]
BranchUnit: TypeAlias = NodeRef | Sequence[NodeRef]


@dataclass
class _FlowNodeEntry:
    callable: NodeRef
    key: tuple[int, int] | tuple[int, None]
    step: BaseNode
    group: Group


class Flow:
    """One typed flow: nodes, start/finish contracts and compilation.

    Mutable authoring object; ``compile()`` validates and freezes the wiring in
    the runnable ``Application``.  A ``Flow`` has no separate ``seed_type`` /
    ``answer_type`` constructor settings: those contracts are inferred from the
    node marked with ``start(...)`` and the node marked with ``finish(...)``.
    """

    def __init__(
        self,
        *,
        name: str | None = None,
        allow_cycles: bool | Sequence[type | str] = False,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
    ) -> None:
        self._pipeline = Pipeline(
            name=name,
            allow_cycles=allow_cycles,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
        )
        self._nodes: list[_FlowNodeEntry] = []
        self._start: _FlowNodeEntry | None = None
        self._finish: _FlowNodeEntry | None = None

    @property
    def name(self) -> str:
        return self._pipeline.name

    @property
    def pipeline(self) -> Pipeline:
        """The underlying compiled definition (advanced/introspection)."""
        return self._pipeline

    @property
    def groups(self) -> list[Group]:
        """The scheduling units registered so far (introspection/advanced)."""
        return list(self._pipeline.groups)

    @property
    def seed_type(self) -> type[BaseModel] | None:
        return self._pipeline.seed_type

    @property
    def seed_field(self) -> str:
        return self._pipeline.seed_field

    @property
    def answer_type(self) -> type[BaseModel] | None:
        return self._pipeline.answer_type

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        return self._pipeline.seed_types

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        return self._pipeline.terminal_types

    # --------------------------------------------------------------- nodes
    def _entry(self, fn: NodeRef) -> _FlowNodeEntry:
        key = callable_key(fn)
        for entry in self._nodes:
            if entry.key == key:
                return entry
        raise TypeError(
            "Flow.start/finish: callable is not registered; call flow.node(fn) first"
        )

    def _register_entry(
        self,
        fn: NodeRef,
        *,
        step: BaseNode,
        group: Group,
        marker_base: str,
    ) -> _FlowNodeEntry:
        key = callable_key(fn)
        if any(entry.key == key for entry in self._nodes):
            raise ValueError(f"Flow {self.name!r}: node callable is already registered")
        step._human_marker_base = marker_base
        entry = _FlowNodeEntry(fn, key, step, group)
        self._nodes.append(entry)
        for index, answer_type in enumerate(getattr(step, "_human_answers", ())):
            consume, bridge = make_human_bridge(step, answer_type, index=index)
            self._pipeline.on(
                [consume],
                bridge,
                name=f"{group.name}:human:{answer_type.__name__}:{index}",
            )
        return entry

    @overload
    def node(
        self,
        fn: BaseNode,
        *,
        name: str | None = None,
        on: WakeSpec | None = None,
        selects: ParamSelects | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> BaseNode: ...

    @overload
    def node(
        self,
        fn: _F,
        *,
        name: str | None = None,
        on: WakeSpec | None = None,
        selects: ParamSelects | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> _F: ...

    @overload
    def node(
        self,
        fn: None = None,
        *,
        name: str | None = None,
        on: WakeSpec | None = None,
        selects: ParamSelects | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Callable[[_F], _F]: ...

    def node(
        self,
        fn: BaseNode | NodeCallable | None = None,
        *,
        name: str | None = None,
        on: WakeSpec | None = None,
        selects: ParamSelects | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        scope: Scope | str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> BaseNode | NodeCallable | Callable[[_F], _F]:
        """Register a typed callable node and return it unchanged.

        Supports both ``flow.node(fn, ...)`` and ``@flow.node`` /
        ``@flow.node(...)``.  One node becomes an implicit singleton scheduling
        unit; use ``flow.node_group([...])`` when several nodes must share a
        wake contract, policy and atomic commit.
        """
        if fn is None:

            def decorator(func: _F) -> _F:
                self.node(
                    func,
                    name=name,
                    on=on,
                    selects=selects,
                    provenance=provenance,
                    scope=scope,
                    retry=retry,
                    timeout=timeout,
                    priority=priority,
                    concurrency_limit=concurrency_limit,
                    capabilities=capabilities,
                )
                return func

            return decorator

        if isinstance(fn, BaseNode):
            node_step = fn
            gates = node_step.gate_specs() or ()
            handle: NodeRef = fn
        else:
            callable_fn: NodeCallable = fn
            _wrapped, node_step, gates = build_node_step(
                callable_fn, selects=selects, provenance=provenance, scope=scope
            )
            handle = callable_fn
        wake: WakeSpec = list(gates) if on is None else on
        group = self._pipeline.on(
            wake,
            node_step,
            name=name,
            retry=retry,
            timeout=timeout,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )
        assert isinstance(group, Group)
        marker_base = f"{self.name}:{group.name}:{len(self._nodes)}"
        self._register_entry(
            handle, step=node_step, group=group, marker_base=marker_base
        )
        return handle

    def node_group(
        self,
        nodes: Sequence[NodeCallable | BaseNode],
        *,
        on: WakeSpec | None = None,
        name: str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> NodeGroup:
        """Group several typed callable nodes as one scheduling/commit unit.

        The group wakes on the union of each node's gated inputs unless ``on=``
        narrows/overrides the wake contract.  All nodes share the supplied
        retry/timeout/priority/concurrency policy and commit atomically when
        they run in the same generation.
        """
        if not nodes:
            raise ValueError("Flow.node_group needs at least one node")
        built: list[tuple[NodeRef, BaseNode, tuple[Consume, ...]]] = []
        for fn in nodes:
            if isinstance(fn, BaseNode):
                node_step = fn
                gates = node_step.gate_specs() or ()
                handle: NodeRef = fn
            else:
                _wrapped, node_step, gates = build_node_step(fn)
                handle = fn
            built.append((handle, node_step, gates))
        group_name = name or f"{built[0][1].name}_group"
        if any(existing.name == group_name for existing in self._pipeline.groups):
            raise ValueError(
                f"Flow {self.name!r}: group name {group_name!r} is used more "
                "than once; pass name= to distinguish groups"
            )
        if on is None:
            triggers: list[Consume] = []
            for _fn, _step, gates in built:
                triggers.extend(gates)
            wake: WakeSpec = triggers
        else:
            wake = on
        group = NodeGroup(
            nodes=[step for _fn, step, _gates in built],
            on=wake,
            name=group_name,
            retry=retry,
            timeout=timeout,
            priority=priority,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )
        self._pipeline.mount(group)
        for index, (fn, node_step, _gates) in enumerate(built):
            marker_base = f"{self.name}:{group.name}:{len(self._nodes)}:{index}"
            self._register_entry(
                fn, step=node_step, group=group, marker_base=marker_base
            )
        return group

    def include(
        self,
        unit: IncludeTarget,
        *,
        name: str | None = None,
        prefix: str = "",
        on: WakeSpec | None = None,
    ) -> list[NodeGroup]:
        """Include a recipe fragment, NodeGroup, BaseNode or sequence.

        New recipes expose ``flow_groups(*, name=...)`` returning ``NodeGroup``
        (or BaseNode) objects; a single BaseNode is wrapped as a singleton
        group. Included groups are mounted into this Flow and their nodes are
        registered for ``start()`` / ``finish()``.
        """
        groups: list[BaseNode | NodeGroup]
        provider = cast(
            Callable[..., Sequence[BaseNode | NodeGroup]] | None,
            getattr(unit, "flow_groups", None),
        )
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
            node_step = unit
            gates = node_step.gate_specs() or ()
            if not any(getattr(c, "artifact_type", None) is not None for c in gates):
                raise TypeError(
                    "Flow.include: BaseNode needs at least one typed artifact input"
                )
            groups = [
                NodeGroup(
                    nodes=[node_step],
                    on=list(gates),
                    name=name or f"{node_step.name}_group",
                )
            ]
        elif isinstance(unit, NodeGroup):
            groups = [unit]
        elif isinstance(unit, (list, tuple)):
            mounted: list[NodeGroup] = []
            for item in unit:
                mounted.extend(self.include(item, name=name, prefix=prefix, on=on))
            return mounted
        else:
            raise TypeError(
                "Flow.include expects a BaseNode, NodeGroup, recipe with "
                f"flow_groups(), or a sequence; got {type(unit).__name__}"
            )
        mounted_groups: list[NodeGroup] = []
        for raw_group in groups:
            group: Group
            if isinstance(raw_group, BaseNode):
                group = NodeGroup(
                    nodes=[raw_group],
                    on=list(raw_group.gate_specs() or ()),
                    name=f"{raw_group.name}_group",
                )
            else:
                group = raw_group
            if not isinstance(group, Group):
                raise TypeError(
                    "recipe flow_groups() must return NodeGroup/BaseNode objects, "
                    f"got {type(group).__name__}"
                )
            if prefix:
                group.name = f"{prefix}:{group.name}"
            self._pipeline.mount(group)
            for step in group.steps or ():
                if not isinstance(step, BaseNode):
                    raise TypeError(
                        "NodeGroup members must be BaseNode instances, "
                        f"got {type(step).__name__}"
                    )
                marker_base = f"{self.name}:{group.name}:{len(self._nodes)}"
                self._register_entry(
                    step, step=step, group=group, marker_base=marker_base
                )
            mounted_groups.append(group)
        return mounted_groups

    def branch(
        self,
        *,
        on: type[_M],
        key: Callable[[_M], BranchCase],
        cases: Mapping[BranchCase, BranchUnit],
        default: BranchCase | None = None,
        names: Mapping[BranchCase, str] | None = None,
    ) -> list[Group]:
        """Bind typed nodes to the value of an artifact field/route.

        Each case value is a callable/BaseNode or a sequence of them. The case's
        node(s) run only on the matching event (the old conditional-edge
        pattern); all nodes are registered for start/finish lookup.
        """
        self._pipeline._check_mutable()
        ordered: list[tuple[NodeRef, BaseNode]] = []
        prepared_cases: dict[BranchCase, list[BaseNode]] = {}
        for case, members in cases.items():
            if isinstance(members, BaseNode) or callable(members):
                items: list[NodeRef] = [members]
            elif isinstance(members, Sequence) and not isinstance(
                members, (str, bytes)
            ):
                items = list(members)
            else:
                raise TypeError(
                    f"Flow.branch case {case!r} expects a callable/BaseNode "
                    "or a sequence of them"
                )
            steps: list[BaseNode] = []
            for item in items:
                if isinstance(item, BaseNode):
                    step = item
                    handle: NodeRef = item
                elif callable(item):
                    _wrapped, step, _gates = build_node_step(item)
                    handle = item
                else:
                    raise TypeError(
                        "Flow.branch cases accept typed callables or BaseNode "
                        f"objects, got {type(item).__name__}"
                    )
                ordered.append((handle, step))
                steps.append(step)
            if not steps:
                raise ValueError(f"Flow.branch case {case!r} has no nodes")
            prepared_cases[case] = steps
        bound = self._pipeline.branch(
            on=on,
            key=key,
            cases=prepared_cases,
            default=default,
            names=names,
        )
        if len(bound) != len(ordered):
            # Pipeline.branch flattens one group per prepared BaseNode.
            raise RuntimeError("Flow.branch wiring mismatch")
        for (handle, _prepared), group in zip(ordered, bound, strict=True):
            raw_steps = group.steps or ()
            actual = cast(BaseNode, raw_steps[0]) if raw_steps else _prepared
            marker_base = f"{self.name}:{group.name}:{len(self._nodes)}"
            self._register_entry(
                handle, step=actual, group=group, marker_base=marker_base
            )
        return bound

    def stage(
        self,
        name: str,
        *,
        reopen: bool = False,
        wake: WakeMode = "turn",
    ) -> _StageScope:
        """Start a named quiescence-barrier stage (context manager)."""
        return self._pipeline.stage(name, reopen=reopen, wake=wake)

    # ---------------------------------------------------------- start/finish
    def start(
        self,
        node: NodeRef,
        *,
        seed: type[BaseModel] | None = None,
    ) -> Flow:
        """Mark a registered node as the entry point; infer the seed contract."""
        entry = self._entry(node)
        try:
            seed_type = infer_seed(entry.step, seed)
        except TypeError:
            if seed is None or any(
                consume.artifact_type is not None
                for consume in (entry.step.gate_specs() or ())
            ):
                raise
            if not issubclass(seed, BaseModel):
                raise
            seed_type = seed
        if self._start is not None and self._start.key != entry.key:
            raise ValueError(
                f"Flow {self.name!r}: start is already set to another node"
            )
        if (
            self._pipeline.seed_type is not None
            and self._pipeline.seed_type is not seed_type
        ):
            current = self._pipeline.seed_type
            raise ValueError(
                f"Flow {self.name!r}: start seed {seed_type.__name__} conflicts "
                f"with seed_type={getattr(current, '__name__', current)!r}"
            )
        self._start = entry
        self._pipeline.seed_type = seed_type
        self._pipeline._wiring_cache = None
        return self

    def finish(
        self,
        node: NodeRef,
        *,
        answer: type[BaseModel] | None = None,
    ) -> Flow:
        """Mark a registered node as terminal; infer the answer contract."""
        entry = self._entry(node)
        answer_type = infer_answer(entry.step, answer)
        if self._finish is not None and self._finish.key != entry.key:
            raise ValueError(
                f"Flow {self.name!r}: finish is already set to another node"
            )
        if (
            self._pipeline.answer_type is not None
            and self._pipeline.answer_type is not answer_type
        ):
            current = self._pipeline.answer_type
            raise ValueError(
                f"Flow {self.name!r}: finish answer {answer_type.__name__} "
                f"conflicts with answer_type="
                f"{getattr(current, '__name__', current)!r}"
            )
        self._finish = entry
        self._pipeline.answer_type = answer_type
        self._pipeline._wiring_cache = None
        return self

    # ------------------------------------------------------------- inspection
    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
        allow_cycles: bool | Iterable[type | str] | None = None,
    ) -> ValidationReport:
        return self._pipeline.validate(
            budget=budget,
            extra_seed_types=extra_seed_types,
            extra_terminal_types=extra_terminal_types,
            resource_types=resource_types,
            allow_cycles=allow_cycles,
        )

    def wiring(self, *, validate: bool = True) -> WiringReport:
        return self._pipeline.wiring(validate=validate)

    def describe(self) -> ContractReport:
        return self._pipeline.describe()

    def mermaid(self, *, with_stages: bool = True) -> str:
        return self._pipeline.mermaid(with_stages=with_stages)

    def artifacts(self) -> tuple[ArtifactWiring, ...]:
        return self._pipeline.artifacts()

    # -------------------------------------------------------------- compile
    def _require_endpoints(self) -> None:
        missing = []
        if self._start is None:
            missing.append("start(...)")
        if self._finish is None:
            missing.append("finish(...)")
        if missing:
            raise ValueError(
                f"Flow {self.name!r} needs {' and '.join(missing)} before "
                "compile()/run()"
            )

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
        """Validate/freeze this flow and return its runnable application."""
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
            self._pipeline,
            base,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )

    def run(
        self,
        seed: _M | Artifact[_M],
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
        invocation: Invocation | None = None,
        tick: int | None = None,
    ) -> RunResult:
        """One-line compile-and-run convenience for simple scripts."""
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
        seed: _M | Artifact[_M],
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
        invocation: Invocation | None = None,
        tick: int | None = None,
    ) -> RunResult:
        """Async one-line compile-and-run convenience."""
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


__all__ = ["BaseNode", "Flow"]
