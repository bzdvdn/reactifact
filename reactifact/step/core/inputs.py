"""Input-contract normalization: annotations, `Select`, `Consume` and `on=`."""

from __future__ import annotations

import copy
import inspect
import types
from collections.abc import Callable, Sequence
from typing import (
    Annotated,
    Any,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import BaseModel

from ...artifacts import Artifact, ArtifactType
from ...consume import Consume
from ...di import from_key_of, is_injected
from ...events import Event
from ..annotations import When, is_latest_metadata
from ..select import Select, TypedSelect


def _annotation_types(annotation: Any) -> tuple[list[type], bool, bool]:
    """(artifact types, is_list, optional) for a run() parameter annotation."""
    optional = False
    if annotation is inspect.Parameter.empty:
        return [], False, False
    if from_key_of(annotation) is not None or is_injected(annotation):
        return [], False, False
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_types(get_args(annotation)[0])
    if origin is list:
        args = get_args(annotation)
        inner = args[0] if args else Any
        types_, _, _ = _annotation_types(inner)
        return types_, True, False
    if origin in (types.UnionType, Union):
        union_args = [a for a in get_args(annotation) if a is not type(None)]
        optional = len(union_args) != len(get_args(annotation))
        found: list[type] = []
        for arg in union_args:
            sub, _, _ = _annotation_types(arg)
            found.extend(sub)
        return found, False, optional or not union_args
    if origin is Artifact:
        args = get_args(annotation)
        return _annotation_types(args[0] if args else Any)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation], False, False
    return [], False, optional


def _as_consume(item: Any) -> Consume:
    """Normalize type/Select/Consume/Annotated[T, Select] into Consume."""
    if isinstance(item, Select) or hasattr(item, "to_consume"):
        return cast("Consume", item.to_consume())
    origin = get_origin(item)
    if origin is Annotated:
        args = get_args(item)
        base = args[0]
        select = next((meta for meta in args[1:] if isinstance(meta, Select)), None)
        when = next((meta for meta in args[1:] if isinstance(meta, When)), None)
        if select is not None:
            types_, _, _ = _annotation_types(base)
            return select.to_consume(types_[0] if types_ else base)
        return Consume(base, condition=when)
    if isinstance(item, Consume):
        return item
    return Consume(item)


def _read_only_consume(consume: Consume) -> Consume:
    clone = copy.copy(consume)
    clone.wakes = False
    return clone


def _normalize_consumes(
    value: Consume | ArtifactType | Sequence[Consume | ArtifactType] | None,
) -> tuple[Consume, ...] | None:
    if value is None:
        return None
    if (
        isinstance(value, (Consume, TypedSelect, type))
        or get_origin(value) is Annotated
    ):
        items: Sequence[Any] = (value,)
    else:
        items = value
    return tuple(_as_consume(item) for item in items)


def _normalize_selects(value: Any) -> tuple[Consume, ...] | None:
    """Normalize `Select`/type/`Annotated`/`Consume` into runtime specs."""
    if value is None:
        return None
    if (
        isinstance(value, (Select, Consume, TypedSelect, type))
        or get_origin(value) is Annotated
    ):
        items: Sequence[Any] = (value,)
    else:
        items = value
    specs: list[Consume] = []
    for item in items:
        to_consume = getattr(item, "to_consume", None)
        if to_consume is not None:
            specs.append(to_consume())
        else:
            specs.append(_as_consume(item))
    return tuple(specs)


def _normalize_on(value: Any) -> tuple[Consume, ...] | None:
    """Normalize `on=`; a standalone `Select` must name its type."""
    if value is None:
        return None
    if (
        isinstance(value, (Select, Consume, TypedSelect, type))
        or get_origin(value) is Annotated
    ):
        items: Sequence[Any] = (value,)
    else:
        items = value
    specs: list[Consume] = []
    for item in items:
        if isinstance(item, Select):
            if item.artifact_type is None:
                raise TypeError(
                    "on= needs an explicit artifact type: "
                    "use Select[Doc].by_field(...) or Consume(Doc, ...)"
                )
            specs.append(item.to_consume())
        else:
            specs.append(_as_consume(item))
    return tuple(specs) or None


def _derive_consumes(target: Callable[..., Any]) -> tuple[Consume, ...] | None:
    """Derive consumes from a typed run()/function signature."""
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations -> no derivation
        return None
    skip = {
        "self",
        "call",
        "step_call",
        "context",
        "effects",
        "inputs",
    }
    specs: list[Consume] = []
    for name, param in signature.parameters.items():
        if name in skip:
            continue
        annotation = hints.get(name, param.annotation)
        if from_key_of(annotation) is not None or is_injected(annotation):
            continue
        select = None
        when = None
        latest_meta = is_latest_metadata(annotation)
        if get_origin(annotation) is Annotated:
            args = get_args(annotation)
            annotation = args[0]
            select = next((meta for meta in args[1:] if isinstance(meta, Select)), None)
            when = next((meta for meta in args[1:] if isinstance(meta, When)), None)
        if latest_meta:
            continue
        if select is not None and select.deleted_type is not None:
            specs.append(select.to_consume())
            continue
        if annotation is Event:
            continue
        types_, is_collection, is_optional = _annotation_types(annotation)
        is_union = get_origin(annotation) in (types.UnionType, Union)
        required = (
            not is_collection and not is_optional and not is_union and len(types_) == 1
        )
        for artifact_type in types_:
            if select is not None:
                consume = select.to_consume(artifact_type)
                if is_collection and not getattr(consume, "collection", False):
                    consume = copy.copy(consume)
                    consume.collection = True
                specs.append(consume)
            else:
                specs.append(
                    Consume(
                        artifact_type,
                        condition=when,
                        required=required,
                        collection=is_collection,
                    )
                )
    return tuple(specs) or None


def _merge_read_only_consumes(
    existing: tuple[Consume, ...], target: Callable[..., Any]
) -> tuple[Consume, ...]:
    """Add typed artifact params missing from an explicit input list."""
    derived = _derive_consumes(target)
    if not derived:
        return existing
    covered = tuple(
        consume.artifact_type
        for consume in existing
        if consume.artifact_type is not None
    )
    seen = set(covered)
    extras: list[Consume] = []
    for spec in derived:
        artifact_type = spec.artifact_type
        if artifact_type is None or artifact_type in seen:
            continue
        if any(
            isinstance(covered_type, type) and issubclass(artifact_type, covered_type)
            for covered_type in covered
        ):
            continue
        seen.add(artifact_type)
        extras.append(
            Consume(
                artifact_type,
                condition=spec.condition,
                event_types=spec.event_types,
                wakes=False,
            )
        )
    if not extras:
        return existing
    return (*existing, *extras)


__all__ = [
    "_annotation_types",
    "_as_consume",
    "_derive_consumes",
    "_merge_read_only_consumes",
    "_normalize_consumes",
    "_normalize_on",
    "_normalize_selects",
    "_read_only_consume",
]
