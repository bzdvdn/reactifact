"""Node specification and annotation/binding validation helpers."""

from __future__ import annotations

import inspect
import types
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import reduce
from operator import or_
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    TypeGuard,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel

from ...artifacts import Artifact
from ...events import EventType
from ...expectations import (
    AggregateExpectation,
    Expectation,
    ExpectationAction,
)
from ...policy import RetryPolicy
from ...provenance import DERIVED_FROM, RelationRef
from ..annotations import Scope
from .ports import (
    AnyOfPort,
    EventKind,
    NodeHandle,
    PortLike,
    _as_source_port,
    _union_parts,
)
from .registry import DeletionEvent

if TYPE_CHECKING:
    from .core import Flow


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


def _is_model_type(value: object) -> TypeGuard[type[BaseModel]]:
    return isinstance(value, type) and issubclass(value, BaseModel)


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
    from ..compiled import _return_info as compiled_return_info

    return compiled_return_info(annotation)
