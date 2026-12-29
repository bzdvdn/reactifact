"""Return/parameter signature shapes and provenance normalization."""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    TypeGuard,
    Union,
    get_args,
    get_origin,
)

from pydantic import BaseModel

from ...artifacts import Artifact
from ...events import EventType
from ...interrupt import PendingAction, PendingQuestion
from ...provenance import (
    DERIVED_FROM,
    RelationName,
    RelationRef,
    RelationSpec,
    relation_name,
)
from ..primitives import Deleted, Deletion, Human, Linked, Outbox, Updated


@dataclass(frozen=True)
class _ReturnInfo:
    produces: tuple[type[BaseModel], ...]
    human_answers: tuple[type[BaseModel], ...]
    deletes: tuple[type[BaseModel], ...] = ()
    #: Lifecycle event each produced/deleted type emits during a run.
    events: tuple[tuple[type[BaseModel], EventType], ...] = ()


def _is_model_type(value: object) -> TypeGuard[type[BaseModel]]:
    return isinstance(value, type) and issubclass(value, BaseModel)


def _unwrap_annotation(annotation: object) -> object:
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def _generic_arg(annotation: object, wrapper: object) -> object:
    base = _unwrap_annotation(annotation)
    if get_origin(base) is wrapper:
        args = get_args(base)
        return args[0] if args else None
    return None


def _return_info(annotation: object) -> _ReturnInfo | None:
    if annotation in (inspect.Signature.empty, Any, type(None)):
        return None
    origin = get_origin(annotation)
    if origin is Annotated:
        return _return_info(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        produces: list[type[BaseModel]] = []
        humans: list[type[BaseModel]] = []
        deletes: list[type[BaseModel]] = []
        events: list[tuple[type[BaseModel], EventType]] = []
        for part in get_args(annotation):
            if part is type(None):
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
            events.extend(nested.events)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
                tuple(dict.fromkeys(events)),
            )
            or None
        )
    if origin in (list, tuple, set, frozenset):
        produces = []
        humans = []
        deletes = []
        events = []
        for part in get_args(annotation):
            if part is Ellipsis:
                continue
            nested = _return_info(part)
            if nested is None:
                return None
            produces.extend(nested.produces)
            humans.extend(nested.human_answers)
            deletes.extend(nested.deletes)
            events.extend(nested.events)
        return (
            _ReturnInfo(
                tuple(dict.fromkeys(produces)),
                tuple(dict.fromkeys(humans)),
                tuple(dict.fromkeys(deletes)),
                tuple(dict.fromkeys(events)),
            )
            or None
        )
    if origin is Artifact:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), (), (), ((arg, EventType.ARTIFACT_CREATED),))
    if origin is Linked:
        args = get_args(annotation)
        return _return_info(args[0]) if len(args) == 1 else None
    if origin is Human:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (PendingQuestion,),
            (arg,),
            (),
            ((PendingQuestion, EventType.ARTIFACT_CREATED),),
        )
    if origin is Updated:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo((arg,), (), (), ((arg, EventType.ARTIFACT_UPDATED),))
    if origin is Deleted:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (Deletion,),
            (),
            (arg,),
            (
                (Deletion, EventType.ARTIFACT_CREATED),
                (arg, EventType.ARTIFACT_DELETED),
            ),
        )
    if origin is Outbox:
        args = get_args(annotation)
        arg = args[0] if len(args) == 1 else None
        if not _is_model_type(arg):
            return None
        return _ReturnInfo(
            (PendingAction,),
            (),
            (),
            ((PendingAction, EventType.ARTIFACT_CREATED),),
        )
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _ReturnInfo(
            (annotation,), (), (), ((annotation, EventType.ARTIFACT_CREATED),)
        )
    return None


def _human_answer_type(result: Human[Any], annotation: object) -> type[BaseModel]:
    candidates: list[object] = [getattr(result, "__orig_class__", None), annotation]
    base = _unwrap_annotation(annotation)
    if get_origin(base) in (types.UnionType, Union):
        candidates.extend(part for part in get_args(base) if part is not type(None))
    for candidate in candidates:
        inner = _generic_arg(candidate, Human)
        if _is_model_type(inner):
            return inner
    raise TypeError(
        "Flow.node: Human requests need a typed answer model; annotate the "
        "node return as -> Human[Answer] or instantiate Human[Answer](...)"
    )


def _result_annotation_parts(annotation: object, count: int) -> list[object]:
    base = _unwrap_annotation(annotation)
    origin = get_origin(base)
    if origin in (tuple, list):
        args = get_args(base)
        if len(args) == 2 and args[1] is Ellipsis:
            return [args[0]] * count
        if len(args) == count:
            return list(args)
    return [None] * count


def _normalize_link_relation(relation: object) -> str:
    if isinstance(relation, (RelationName, RelationSpec)):
        name = relation_name(relation)
        if name:
            return name
    if isinstance(relation, str) and relation:
        return relation
    raise TypeError(
        "Linked.links entries need a non-empty RelationName, RelationSpec or "
        f"string as relation, got {relation!r}"
    )


def _link_target_id(target: object) -> str:
    if isinstance(target, str) and target:
        return target
    value = getattr(target, "id", None)
    if isinstance(value, str) and value:
        return value
    raise TypeError(
        "Linked.links targets must be artifact handles/ids, got "
        f"{type(target).__name__}"
    )


def _normalize_provenance(
    value: RelationRef | bool | None,
) -> str | None:
    if value is None or value is False:
        return None
    if value is True:
        return str(DERIVED_FROM)
    if isinstance(value, (RelationName, RelationSpec)):
        return relation_name(value)
    if isinstance(value, str):
        if not value:
            raise TypeError("Flow.node provenance= must be non-empty")
        return value
    raise TypeError("Flow.node provenance= must be a RelationRef, bool or None")
