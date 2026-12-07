"""Return-style change instructions a step can produce directly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic

from pydantic import BaseModel
from typing_extensions import TypeVar

from ...artifacts import Artifact

_T = TypeVar("_T", bound=BaseModel, default=Any)
_S = TypeVar("_S", bound=BaseModel, default=Any)


@dataclass(frozen=True)
class Emit(Generic[_T]):
    """A return-style instruction: create `data` with an explicit id and links.

    `@step` functions can return a model, but then the runtime picks the id.
    Return `Emit(Model(...), id="answer:42")` when the id must be stable, and
    optionally attach provenance in the same expression:

        return Emit(Answer(text=...), id=f"answer:{q.id}",
                    links=(("supported_by", evidence),))

    With an id that already exists, `Emit` refreshes the artifact (a new
    version) — the return-style equivalent of `Effects.upsert`. Use `Ensure`
    when an existing artifact should be left untouched instead.
    """

    data: _T
    id: str | None = None
    links: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True)
class Ensure(Generic[_T]):
    """A return-style idempotent create: create only if the id is absent.

    `Ensure(Model(...), id="answer:42")` mirrors `Effects.create_once`;
    `Ensure(Model(...), source=question)` mirrors `Effects.create_once_from`
    (the id is `f"{prefix or type(data).__name__.lower()}:{source.id}"`).
    Links are applied only when the artifact is actually created; if it already
    exists, the instruction is a no-op (no new version, no links).
    """

    data: _T
    id: str | None = None
    source: Any = None
    prefix: str | None = None
    links: tuple[tuple[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if (self.id is None) == (self.source is None):
            raise ValueError("Ensure needs exactly one of id= or source=")


class Edit(Generic[_T]):
    """A return-style update: change fields of an existing artifact.

    `Edit(ticket, status="closed")` compiles to `effects.update(...)`, so a
    chain of `effects.update` calls is not needed for the common case.
    """

    __slots__ = ("artifact", "fields", "expected_version")

    def __init__(
        self,
        artifact: Artifact[_T] | str,
        *,
        expected_version: int | None = None,
        **fields: Any,
    ):
        self.artifact = artifact
        self.expected_version = expected_version
        self.fields = fields


class Drop(Generic[_T]):
    """A return-style delete: remove an artifact."""

    __slots__ = ("artifact",)

    def __init__(self, artifact: Artifact[_T] | str):
        self.artifact = artifact


class Relate(Generic[_S, _T]):
    """A return-style link: `source —relation→ target`."""

    __slots__ = ("source", "relation", "target")

    def __init__(
        self, source: Artifact[_S] | str, relation: str, target: Artifact[_T] | str
    ):
        self.source = source
        self.relation = relation
        self.target = target


__all__ = ["Drop", "Edit", "Emit", "Ensure", "Relate"]
