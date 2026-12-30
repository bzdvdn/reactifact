"""Stage authoring: named execution phases and their scoped builder."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from pydantic import BaseModel

from ..consume import DuplicatePolicy
from ..expectations import AggregateExpectation, Expectation, ExpectationAction
from ..policy import RetryPolicy
from ..provenance import DERIVED_FROM, RelationRef
from ..runtime.schedule import WakeMode
from .annotations import Scope

if TYPE_CHECKING:
    from .flow import (
        AnyOfPort,
        Flow,
        InputPort,
        NodeHandle,
        Port,
        PortLike,
        TypeRegistry,
    )

U = TypeVar("U", bound=BaseModel)


@dataclass
class _StageSpec:
    name: str
    reopen: bool = False
    wake: WakeMode = "turn"
    nodes: list[Any] = field(default_factory=list)


class FlowStage:
    """Stage-scoped builder passed to recipes and used as ``with ... as s``.

    Every node registered through this handle belongs to the stage; input and
    output declarations delegate to the underlying `Flow`.
    """

    def __init__(self, flow: Flow, spec: _StageSpec) -> None:
        self._flow = flow
        self._spec = spec
        self._closed = False

    @property
    def flow(self) -> Flow:
        return self._flow

    @property
    def name(self) -> str:
        return self._spec.name

    @property
    def reopen(self) -> bool:
        return self._spec.reopen

    @property
    def wake(self) -> WakeMode:
        return self._spec.wake

    @property
    def nodes(self) -> tuple[str, ...]:
        return tuple(node.name for node in self._spec.nodes)

    @property
    def types(self) -> TypeRegistry:
        return self._flow.types

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError(
                f"Flow {self._flow.name!r}: stage {self.name!r} is already closed"
            )

    def node(
        self,
        fn: Callable[..., Any],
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
        self._require_open()
        return self._flow._add_node(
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
            expectations=expectations,
            aggregate_expectations=aggregate_expectations,
            on_expectation_violation=on_expectation_violation,
            quarantine_policy=quarantine_policy,
            stage=self._spec,
        )

    def chain(
        self,
        source: Any,
        *steps: Callable[..., object] | NodeHandle[Any],
    ) -> NodeHandle[Any]:
        """Mount a linear chain of nodes inside this stage; return the last."""
        self._require_open()
        return self._flow._chain(source, *steps, stage=self._spec)

    def fanout(
        self,
        source: Any,
        *steps: Callable[..., object] | NodeHandle[Any],
    ) -> tuple[NodeHandle[Any], ...]:
        """Mount independent consumers of one source inside this stage."""
        self._require_open()
        return self._flow._fanout(source, *steps, stage=self._spec)

    def input(self, model: type[U], *, name: str | None = None) -> Port[U]:
        self._require_open()
        return self._flow.input(model, name=name)

    def waive_expectation(self, *args: Any, **kwargs: Any) -> Any:
        self._require_open()
        return self._flow.waive_expectation(*args, **kwargs)

    def acknowledge_stage_promotion(self, *args: Any, **kwargs: Any) -> Any:
        self._require_open()
        return self._flow.acknowledge_stage_promotion(*args, **kwargs)

    def watch(self, model: type[U], *, name: str | None = None) -> Port[U]:
        self._require_open()
        return self._flow.watch(model, name=name)

    def any_of(self, *ports: PortLike) -> AnyOfPort[Any]:
        self._require_open()
        return self._flow.any_of(*ports)

    def join(
        self,
        *ports: Port[Any],
        key: Callable[[Any], Any] | None = None,
        debounce: bool = False,
        on_duplicate: DuplicatePolicy = "error",
    ) -> tuple[Port[Any], ...]:
        self._require_open()
        return self._flow.join(
            *ports, key=key, debounce=debounce, on_duplicate=on_duplicate
        )

    def connect(
        self,
        source: PortLike,
        target: InputPort[Any],
        *,
        relate: RelationRef | None = None,
    ) -> FlowStage:
        self._require_open()
        self._flow.connect(source, target, relate=relate)
        return self

    def output(self, port: NodeHandle[Any] | Port[Any]) -> FlowStage:
        self._require_open()
        self._flow.output(port)
        return self

    def __enter__(self) -> FlowStage:
        if self._closed:
            raise RuntimeError(
                f"Flow {self._flow.name!r}: stage {self.name!r} is already closed"
            )
        if self._flow._active_stage is not None:
            raise ValueError("Flow.stage cannot be nested")
        self._flow._active_stage = self
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._flow._active_stage = None
        self._closed = True
        if not self._spec.nodes:
            if self._spec in self._flow._stages:
                self._flow._stages.remove(self._spec)
                self._flow._touch()
            if exc_type is None:
                raise ValueError(
                    f"Flow {self._flow.name!r}: stage {self.name!r} has no nodes; "
                    "add nodes with stage.node(...) or pass the stage to a recipe"
                )


__all__ = ["FlowStage"]
