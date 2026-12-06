"""Explicit dependency markers for tools and other injectable parameters.

`RuntimeResources` resolves a plain-class annotation automatically. Use
`Inject()` when the type would otherwise look like data (a dataclass, a
protocol, a datetime) or when the intent should be obvious:

    k8s: Annotated[K8sClient, Inject()]

The runtime strips the marker before resolving and the parameter never enters
the model's JSON schema.

`Depends` is a subclass kept for FastAPI familiarity; prefer `Inject`, which
describes what actually happens (a registered collaborator is injected, not a
provider callable being invoked).

Use `FromKey(KEY)` when the resource is registered under a `ResourceKey` — two
instances of one type, or a value with no useful injectable type:

    providers: Annotated[list[DocumentProvider], FromKey(DOCUMENT_PROVIDERS)]
"""

from __future__ import annotations

import types
from typing import Annotated, Any, Union, get_args, get_origin


class Inject:
    """Marks an `Annotated[T, Inject()]` parameter as an injected collaborator."""

    __slots__ = ()


class Depends(Inject):
    """FastAPI-style alias for `Inject`; both mean "inject the registered type"."""

    __slots__ = ()


def optional_base(annotation: Any) -> tuple[Any, bool]:
    """Return `(T, True)` for `T | None` / `Optional[T]`, else `(annotation, False)`."""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        members = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(members) == 1:
            return members[0], True
    return annotation, False


def from_key_of(annotation: Any) -> Any | None:
    """The `ResourceKey` carried by `Annotated[T, FromKey(KEY)]`, if any."""
    if get_origin(annotation) is not Annotated:
        return None
    for meta in get_args(annotation)[1:]:
        if isinstance(meta, FromKey):
            return meta.key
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


__all__ = ["Depends", "FromKey", "Inject", "optional_base"]
