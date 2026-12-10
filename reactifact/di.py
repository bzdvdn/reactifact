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

Use `FromKey(KEY)` when the resource is registered under a `ResourceKey` — two
instances of one type, a protocol/callable, or a value with no useful
injectable type:

    providers: Annotated[list[DocumentProvider], FromKey(DOCUMENT_PROVIDERS)]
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


def is_injected(annotation: Any) -> bool:
    """Whether `annotation` is (or wraps) `Annotated[T, Inject()]`.

    Accepts both ``Injected[T]`` and ``Injected[T] | None`` — the marker is
    looked up after unwrapping an optional union, so the two spellings are
    interchangeable.
    """
    base, _ = optional_base(annotation)
    if get_origin(base) is not Annotated:
        return False
    return any(isinstance(meta, Inject) for meta in get_args(base)[1:])


def from_key_of(annotation: Any) -> Any | None:
    """The `ResourceKey` carried by `Annotated[T, KEY]`, if any.

    `Annotated[T, FromKey(KEY)]` is the legacy spelling and keeps working.
    """
    if get_origin(annotation) is not Annotated:
        return None
    from .resources import ResourceKey

    for meta in get_args(annotation)[1:]:
        if isinstance(meta, FromKey):
            return meta.key
        if isinstance(meta, ResourceKey):
            return meta
    return None


class FromKey:
    """Marks `Annotated[T, FromKey(resource_key)]` as a keyed resource.

    Use it when two resources share one type, or when the dependency has no
    useful type of its own:

        DOCUMENT_PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")
        providers: Annotated[list[DocumentProvider], FromKey(DOCUMENT_PROVIDERS)]
    """

    __slots__ = ("key",)

    def __init__(self, key: Any):
        self.key = key


__all__ = [
    "Depends",
    "FromKey",
    "Inject",
    "Injected",
    "is_injected",
    "optional_base",
]
