"""Explicit dependency markers for tools, steps and other injectable parameters.

`RuntimeResources` resolves a plain-class annotation automatically. Use
`Injected[T]` (= `Annotated[T, Inject()]`) when the type would otherwise look
like data (a pydantic/dataclass collaborator, a `NewType` key) or when the
intent should be obvious:

    settings: Injected[Settings]

The runtime strips the marker before resolving; the parameter never enters a
tool's JSON schema and is not derived as a step artifact.

`Depends` is a subclass kept for FastAPI familiarity; prefer `Inject`, which
describes what actually happens (a registered collaborator is injected, not a
provider callable being invoked).

Use `Annotated[T, KEY]` when the resource is registered under a `ResourceKey`
— two instances of one type, a protocol/callable, or a value with no useful
injectable type:

    providers: Annotated[list[DocumentProvider], DOCUMENT_PROVIDERS]
"""

from __future__ import annotations

import types
from typing import Annotated, Any, TypeAlias, TypeVar, Union, get_args, get_origin


class Inject:
    """Marks an `Annotated[T, Inject()]` parameter as an injected collaborator."""

    __slots__ = ()


class Depends(Inject):
    """FastAPI-style alias for `Inject`; both mean "inject the registered type"."""

    __slots__ = ()


T = TypeVar("T")

#: Short generic form of ``Annotated[T, Inject()]`` for injected parameters::
#:
#:     settings: Injected[Settings]
#:
#: It expands to the same annotation, so schema derivation, step input
#: derivation and resolution treat it exactly like the explicit `Annotated`
#: form; the parameter stays statically typed as `Settings`. Use it for
#: pydantic/dataclass collaborators and for `NewType` keys, which the default
#: type heuristic would otherwise read as data.
Injected: TypeAlias = Annotated[T, Inject()]


def optional_base(annotation: Any) -> tuple[Any, bool]:
    """Return `(T, True)` for `T | None` / `Optional[T]`, else `(annotation, False)`."""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        members = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(members) == 1:
            return members[0], True
    return annotation, False


def strip_annotated(annotation: Any) -> Any:
    """Strip one or more outer ``Annotated[...]`` layers."""
    while get_origin(annotation) is Annotated:
        annotation = get_args(annotation)[0]
    return annotation


def is_optional(annotation: Any) -> bool:
    """Whether ``annotation`` is optional after unwrapping ``Annotated``.

    Handles both ``T | None`` and ``Annotated[T | None, ...]``, as well as
    ``Annotated[T, ...] | None``.
    """
    base = strip_annotated(annotation)
    origin = get_origin(base)
    if origin in (Union, types.UnionType):
        return any(arg is type(None) for arg in get_args(base))
    return False


def is_injected(annotation: Any) -> bool:
    """Whether `annotation` is (or wraps) `Annotated[T, Inject()]`.

    Accepts both ``Injected[T]`` / ``Injected[T] | None`` and
    ``Injected[T | None]`` — the marker is found through optional unions on
    either side of the ``Annotated`` layer.
    """
    base, _ = optional_base(annotation)
    if get_origin(base) is Annotated and any(
        isinstance(meta, Inject) for meta in get_args(base)[1:]
    ):
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        return any(
            is_injected(arg) for arg in get_args(annotation) if arg is not type(None)
        )
    return False


def from_key_of(annotation: Any) -> Any | None:
    """The `ResourceKey` carried by ``Annotated[T, KEY]``, through optional unions."""
    from .resources import ResourceKey

    origin = get_origin(annotation)
    if origin is Annotated:
        for meta in get_args(annotation)[1:]:
            if isinstance(meta, ResourceKey):
                return meta
        return from_key_of(get_args(annotation)[0])
    if origin in (Union, types.UnionType):
        for arg in get_args(annotation):
            if arg is type(None):
                continue
            key = from_key_of(arg)
            if key is not None:
                return key
    return None


__all__ = [
    "Depends",
    "Inject",
    "Injected",
    "from_key_of",
    "is_injected",
    "is_optional",
    "optional_base",
    "strip_annotated",
]
