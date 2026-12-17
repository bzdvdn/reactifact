"""Output-contract normalization and inference from return annotations."""

from __future__ import annotations

import inspect
import types
from collections.abc import Callable, Sequence
from typing import Annotated, Any, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel

from ...artifacts import ArtifactType
from ...effects import Handle
from ...interaction import Act, Ask, Resume
from ...interrupt import PendingAction, PendingQuestion
from ...patches import Patch
from .instructions import Drop, Edit, Emit, Ensure, Relate


def _normalize_types(
    value: ArtifactType | Sequence[ArtifactType] | None,
    *,
    label: str = "types",
) -> tuple[ArtifactType, ...] | None:
    if value is None:
        return None
    if isinstance(value, type):
        return (value,)
    try:
        items = tuple(value)
    except TypeError as exc:
        raise TypeError(
            f"{label} must be an artifact type or a sequence of them, got {value!r}"
        ) from exc
    for item in items:
        if not isinstance(item, type):
            raise TypeError(
                f"{label} must contain artifact types (model classes), "
                f"got {item!r}. A step may return None without changing "
                f"{label}; use the model type itself."
            )
    return items


def _return_types(annotation: Any) -> tuple[type[BaseModel], ...] | None:
    """Artifact types created by a return annotation, or None if unclear.

    `()` means "this instruction creates nothing" (`Edit`/`Drop`/`Relate`);
    None means "cannot infer statically" (`Patch`, `None`, bare `Emit`/`Ensure`).
    """
    if annotation is inspect.Parameter.empty or annotation is Any:
        return None
    if annotation is type(None):
        return None
    origin = get_origin(annotation)
    if origin is Annotated:
        return _return_types(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        found: list[type[BaseModel]] = []
        for part in get_args(annotation):
            if part is type(None):
                continue
            nested = _return_types(part)
            if nested is None:
                return None
            found.extend(nested)
        return tuple(dict.fromkeys(found))
    if origin in (tuple, list, set, frozenset):
        found = []
        for part in get_args(annotation):
            if part is Ellipsis:
                continue
            nested = _return_types(part)
            if nested is None:
                return None
            found.extend(nested)
        return tuple(dict.fromkeys(found))
    if origin in (Emit, Ensure):
        args = get_args(annotation)
        return _return_types(args[0]) if args else None
    if origin is Handle:
        args = get_args(annotation)
        return _return_types(args[0]) if args else None
    from ...flow.primitives import Outbox

    if origin is Outbox:
        return (PendingAction,)
    if origin in (Edit, Drop, Relate):
        return ()
    if annotation is Ask:
        return (PendingQuestion,)
    if annotation is Act:
        return (PendingAction,)
    if annotation is Resume:
        return ()
    if isinstance(annotation, type):
        if issubclass(annotation, (Edit, Drop, Relate)):
            return ()
        if annotation in (Emit, Ensure, Handle, Patch):
            return None
        if issubclass(annotation, BaseModel):
            return (annotation,)
    return None


def infer_produces(target: Callable[..., Any]) -> tuple[type[BaseModel], ...] | None:
    """Infer the create contract from a step function/method return annotation."""
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations need explicit produces
        return None
    return _return_types(hints.get("return", signature.return_annotation))


def _annotation_has_change_instruction(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_has_change_instruction(get_args(annotation)[0])
    if origin in (types.UnionType, Union):
        return any(
            _annotation_has_change_instruction(part) for part in get_args(annotation)
        )
    if origin in (list, tuple, set, frozenset):
        return any(
            _annotation_has_change_instruction(part) for part in get_args(annotation)
        )
    if origin in (Emit, Ensure, Edit, Drop, Relate, Handle):
        return True
    if annotation in (Ask, Act, Resume):
        return True
    return isinstance(annotation, type) and issubclass(
        annotation, (Emit, Ensure, Edit, Drop, Relate, Handle)
    )


def return_uses_change_instruction(target: Callable[..., Any]) -> bool:
    """Whether the return annotation names a return-style change instruction."""
    try:
        hints = get_type_hints(target, include_extras=True)
        signature = inspect.signature(target)
    except Exception:  # noqa: BLE001 — unresolved annotations: keep the default
        return False
    return _annotation_has_change_instruction(
        hints.get("return", signature.return_annotation)
    )


__all__ = [
    "_normalize_types",
    "_return_types",
    "infer_produces",
    "return_uses_change_instruction",
]
