"""Input-contract normalization: annotations, `Select`, `Consume` and `on=`."""

from __future__ import annotations

import copy
import inspect
import types
from collections.abc import Callable, Mapping, Sequence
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


_PARAM_SKIP_NAMES = frozenset(
    {
        "self",
        "call",
        "step_call",
        "context",
        "effects",
        "progress",
        "request",
        "event",
        "invocation",
        "inputs",
        "trigger",
    }
)


def _normalize_param_selects(value: Any) -> dict[str, Select] | None:
    """Normalize the per-parameter `selects={name: Select}` mapping."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise TypeError(
            "selects= takes a mapping {parameter_name: Select}; "
            "use select= for a type-level selection"
        )
    resolved: dict[str, Select] = {}
    for name, item in value.items():
        if not isinstance(name, str) or not name:
            raise TypeError("selects= keys must be non-empty parameter names")
        if isinstance(item, TypedSelect):
            item = item.to_select()
        if not isinstance(item, Select):
            raise TypeError(
                f"selects[{name!r}] must be a Select (e.g. Select[Doc].by_field(...))"
            )
        resolved[name] = item
    return resolved or None


def _param_types(
    target: Callable[..., Any],
    mapping: Mapping[str, Select],
    *,
    step_name: str = "",
) -> dict[str, list[type]]:
    """Validate `selects={name: Select}` against a step signature.

    Raises `TypeError` for an unknown parameter, a collaborator/resource, a
    multi-type union, a `Latest()` ambient read, or a `Select` whose bound type
    does not match the annotation.
    """
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception as exc:  # noqa: BLE001 — a bad annotation is a config error
        raise TypeError(
            f"selects= needs resolvable annotations for "
            f"{step_name or target!r}; define Select keys at module level "
            "when using `from __future__ import annotations`"
        ) from exc
    params = {p.name: p for p in signature.parameters.values() if p.name != "self"}
    unknown = sorted(set(mapping) - set(params))
    if unknown:
        available = sorted(name for name in params if name not in _PARAM_SKIP_NAMES)
        raise TypeError(
            f"selects= names unknown parameter(s) {unknown}; "
            f"available parameters: {available}"
        )
    artifact_types: dict[str, list[type]] = {}
    for name, param in params.items():
        annotation = hints.get(name, param.annotation)
        if name in _PARAM_SKIP_NAMES or is_latest_metadata(annotation):
            continue
        if name in mapping and get_origin(annotation) is Annotated:
            metadata = get_args(annotation)[1:]
            if any(isinstance(meta, Select) for meta in metadata):
                raise TypeError(
                    f"selects[{name!r}] conflicts with Annotated[..., Select] on "
                    f"{name!r}; keep one"
                )
        types_, _, _ = _annotation_types(annotation)
        if types_:
            artifact_types[name] = types_
    not_inputs = sorted(set(mapping) - set(artifact_types))
    if not_inputs:
        raise TypeError(
            f"selects= can only narrow artifact inputs; {not_inputs} is a "
            "collaborator, resource or non-artifact parameter"
        )
    for name, select in mapping.items():
        types_ = artifact_types[name]
        if len(types_) != 1:
            names = ", ".join(t.__name__ for t in types_)
            raise TypeError(
                f"selects[{name!r}] needs one artifact type, but {name} is "
                f"annotated with {names}; narrow the annotation first"
            )
        declared = select.artifact_type
        artifact_type = types_[0]
        if declared is not None and not (
            artifact_type is declared
            or (isinstance(declared, type) and issubclass(artifact_type, declared))
            or (isinstance(artifact_type, type) and issubclass(declared, artifact_type))
        ):
            raise TypeError(
                f"selects[{name!r}] is Select[{declared.__name__}], but {name} "
                f"is annotated {artifact_type.__name__}"
            )
    return artifact_types


def _param_select_consumes(
    target: Callable[..., Any], mapping: Mapping[str, Select]
) -> tuple[Consume, ...]:
    """Runtime input specs for a validated per-parameter `selects=` mapping."""
    hints = get_type_hints(target, include_extras=True)
    signature = inspect.signature(target)
    params = {p.name: p for p in signature.parameters.values()}
    consumes: list[Consume] = []
    for name, select in mapping.items():
        annotation = hints.get(name, params[name].annotation)
        types_, is_collection, optional = _annotation_types(annotation)
        consume = select.to_consume(types_[0])
        if is_collection and not getattr(consume, "collection", False):
            consume = copy.copy(consume)
            consume.collection = True
        if optional and getattr(consume, "required", True):
            consume = copy.copy(consume)
            consume.required = False
        consumes.append(consume)
    return tuple(consumes)


def _merge_param_selects(
    target: Callable[..., Any], mapping: Mapping[str, Select]
) -> tuple[Consume, ...]:
    """Mapped per-parameter selections plus read-only derived inputs."""
    explicit = _param_select_consumes(target, mapping)
    derived = _derive_consumes(target, skip=frozenset(mapping)) or ()
    return (*explicit, *(_read_only_consume(spec) for spec in derived))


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


def _derive_consumes(
    target: Callable[..., Any], *, skip: frozenset[str] = frozenset()
) -> tuple[Consume, ...] | None:
    """Derive consumes from a typed run()/function signature.

    `skip` excludes parameters already claimed by an explicit per-parameter
    `selects=` mapping.
    """
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations -> no derivation
        return None
    skipped = {
        "self",
        "call",
        "step_call",
        "context",
        "effects",
        "inputs",
    } | set(skip)
    specs: list[Consume] = []
    for name, param in signature.parameters.items():
        if name in skipped:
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
    "_merge_param_selects",
    "_merge_read_only_consumes",
    "_normalize_consumes",
    "_normalize_on",
    "_normalize_param_selects",
    "_normalize_selects",
    "_param_select_consumes",
    "_param_types",
    "_read_only_consume",
]
