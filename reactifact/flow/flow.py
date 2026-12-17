"""Flow — the clean node-first authoring surface (experimental core).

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

The implementation currently compiles onto the existing runtime/Group/Step
machinery; the old public authoring names remain temporarily available while
recipes/tools and the repository are migrated to this surface.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar, cast, overload

from pydantic import BaseModel

from ..application import Application
from ..budget import Budget
from ..config import RunConfig
from ..group import Group
from ..pipeline import Pipeline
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

_UNSET: Any = object()
_F = TypeVar("_F", bound=Callable[..., Any])


@dataclass
class _FlowNodeEntry:
    callable: Any
    key: Any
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
    ) -> None:
        self._pipeline = Pipeline(name=name, allow_cycles=allow_cycles)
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
    def seed_type(self) -> type[BaseModel] | None:
        return self._pipeline.seed_type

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
    def _entry(self, fn: Any) -> _FlowNodeEntry:
        key = callable_key(fn)
        for entry in self._nodes:
            if entry.key == key:
                return entry
        raise TypeError(
            "Flow.start/finish: callable is not registered; call flow.node(fn) first"
        )

    def _register_entry(
        self,
        fn: Any,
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
        on: Any | None = None,
        selects: Mapping[str, Any] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        retry: Any = None,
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
        on: Any | None = None,
        selects: Mapping[str, Any] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        retry: Any = None,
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
        on: Any | None = None,
        selects: Mapping[str, Any] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        retry: Any = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Callable[[_F], _F]: ...

    def node(
        self,
        fn: Any = None,
        *,
        name: str | None = None,
        on: Any | None = None,
        selects: Mapping[str, Any] | None = None,
        provenance: RelationName | str | bool | None = DERIVED_FROM,
        retry: Any = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Any:
        """Register a typed callable node and return it unchanged.

        Supports both ``flow.node(fn, ...)`` and ``@flow.node`` /
        ``@flow.node(...)``.  One node becomes an implicit singleton scheduling
        unit; use ``flow.node_group([...])`` when several nodes must share a
        wake contract, policy and atomic commit.
        """
        if fn is None:

            def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
                return self.node(
                    func,
                    name=name,
                    selects=selects,
                    provenance=provenance,
                    retry=retry,
                    timeout=timeout,
                    priority=priority,
                    concurrency_limit=concurrency_limit,
                    capabilities=capabilities,
                )

            return decorator

        if isinstance(fn, BaseNode):
            node_step = fn
            gates = node_step.gate_specs() or ()
            handle: Any = fn
        else:
            _wrapped, node_step, gates = build_node_step(
                fn, selects=selects, provenance=provenance
            )
            handle = fn
        wake: Any = list(gates) if on is None else on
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
        nodes: Sequence[Callable[..., Any]],
        *,
        on: Any | None = None,
        name: str | None = None,
        retry: Any = None,
        timeout: float | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
    ) -> Group:
        """Group several typed callable nodes as one scheduling/commit unit.

        The group wakes on the union of each node's gated inputs unless ``on=``
        narrows/overrides the wake contract.  All nodes share the supplied
        retry/timeout/priority/concurrency policy and commit atomically when
        they run in the same generation.
        """
        if not nodes:
            raise ValueError("Flow.node_group needs at least one node")
        built: list[tuple[Any, BaseNode, tuple[Any, ...]]] = []
        for fn in nodes:
            if isinstance(fn, BaseNode):
                node_step = fn
                gates = node_step.gate_specs() or ()
                handle: Any = fn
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
            triggers: list[Any] = []
            for _fn, _step, gates in built:
                triggers.extend(gates)
            wake: Any = triggers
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
        unit: Any,
        *,
        name: str | None = None,
        prefix: str = "",
        on: Any | None = None,
    ) -> list[Any]:
        """Include a recipe fragment, NodeGroup, BaseNode or sequence.

        New recipes expose ``flow_groups(*, name=...)`` returning ``NodeGroup``
        (or BaseNode) objects; a single BaseNode is wrapped as a singleton
        group. Included groups are mounted into this Flow and their nodes are
        registered for ``start()`` / ``finish()``.
        """
        groups: list[Any]
        provider = getattr(unit, "flow_groups", None)
        if callable(provider):
            provider_name = name or getattr(unit, "name", "recipe")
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
            mounted: list[Any] = []
            for item in unit:
                mounted.extend(self.include(item, name=name, prefix=prefix, on=on))
            return mounted
        else:
            raise TypeError(
                "Flow.include expects a BaseNode, NodeGroup, recipe with "
                f"flow_groups(), or a sequence; got {type(unit).__name__}"
            )
        mounted_groups: list[Any] = []
        for group in groups:
            if isinstance(group, BaseNode):
                group = NodeGroup(
                    nodes=[group],
                    on=list(group.gate_specs() or ()),
                    name=f"{group.name}_group",
                )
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
        on: type[BaseModel] | Any,
        key: Callable[[Any], Any],
        cases: Mapping[Any, Any],
        default: Any | None = None,
        names: Mapping[Any, str] | None = None,
    ) -> list[Any]:
        """Bind typed nodes to the value of an artifact field/route.

        Each case value is a callable/BaseNode or a sequence of them. The case's
        node(s) run only on the matching event (the old conditional-edge
        pattern); all nodes are registered for start/finish lookup.
        """
        self._pipeline._check_mutable()
        ordered: list[tuple[Any, BaseNode]] = []
        prepared_cases: dict[Any, list[BaseNode]] = {}
        for case, members in cases.items():
            if isinstance(members, BaseNode) or callable(members):
                items = [members]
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
                    handle: Any = item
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
        wake: Any = "turn",
    ) -> Any:
        """Start a named quiescence-barrier stage (context manager)."""
        return self._pipeline.stage(name, reopen=reopen, wake=wake)

    # ---------------------------------------------------------- start/finish
    def start(
        self,
        node: Callable[..., Any] | BaseNode,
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
        node: Callable[..., Any] | BaseNode,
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
    def validate(self, **kwargs: Any) -> Any:
        return self._pipeline.validate(**kwargs)

    def wiring(self, *, validate: bool = True) -> Any:
        return self._pipeline.wiring(validate=validate)

    def describe(self) -> Any:
        return self._pipeline.describe()

    def mermaid(self, *, with_stages: bool = True) -> str:
        return self._pipeline.mermaid(with_stages=with_stages)

    def artifacts(self) -> Any:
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
        tracer: Any = None,
        traces: bool | str | Path | Any | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> Application:
        """Validate/freeze this flow and return its runnable application."""
        self._require_endpoints()
        base = config or RunConfig()
        updates: dict[str, Any] = {}
        if resources is not None:
            updates["resources"] = resources
        if budget is not None:
            updates["budget"] = budget
        if tracer is not None:
            updates["tracer"] = tracer
        if traces is not None:
            updates["traces"] = traces
        if updates:
            base = replace(base, **updates)
        return Application(
            self._pipeline,
            base,
            validate=validate,
            strict=strict,
            resource_types=resource_types,
        )

    def run(
        self,
        seed: Any,
        *,
        config: RunConfig | None = None,
        resources: ResourcesSpec = None,
        budget: Budget | None = None,
        tracer: Any = None,
        traces: bool | str | Path | Any | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
        **run_kwargs: Any,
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
        return app.run(seed, **run_kwargs)

    async def arun(
        self,
        seed: Any,
        *,
        config: RunConfig | None = None,
        resources: ResourcesSpec = None,
        budget: Budget | None = None,
        tracer: Any = None,
        traces: bool | str | Path | Any | None = None,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
        **run_kwargs: Any,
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
        return await app.arun(seed, **run_kwargs)


__all__ = ["BaseNode", "Flow"]
