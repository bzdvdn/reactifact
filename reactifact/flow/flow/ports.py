"""Ports, node handles and binding vocabulary for the Flow authoring DSL."""

from __future__ import annotations

import types
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    TypeAlias,
    TypeVar,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel

from ...artifacts import Artifact
from ...consume import DuplicatePolicy
from .registry import DeletionEvent

if TYPE_CHECKING:
    from .core import Flow
    from .spec import _NodeSpec

T = TypeVar("T")
U = TypeVar("U", bound=BaseModel)
EventKind: TypeAlias = Literal["created", "updated", "changed", "deleted"]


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
