"""Typed result primitives for the node-first Flow API.

``Linked`` attaches explicit/dynamic provenance links to a node result;
``Human`` asks a person for a typed answer; ``Outbox`` records a typed outbox
intent for the existing runtime dispatcher.  These are authoring values, not
runtime instructions: the node compiler translates them into the same
context artifacts/effects the low-level Step API uses.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar, Generic, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..types import register as register_type
from .types import LinkSpec

T = TypeVar("T")
TModel = TypeVar("TModel", bound=BaseModel)


class Linked(Generic[T]):
    """A node result plus explicit provenance links from it.

    ``links`` entries are ``(relation, target)`` where relation is a
    ``RelationName`` or custom string and target is an ``Artifact``, an effects
    ``Handle`` or an artifact id string.  The links are applied from every
    artifact created/updated by the wrapped result to each target.
    """

    def __init__(
        self,
        value: T,
        *,
        links: Sequence[LinkSpec] = (),
    ) -> None:
        self.value = value
        self.links = tuple(links)

    def __repr__(self) -> str:
        return f"Linked({self.value!r}, links={self.links!r})"


class Human(Generic[TModel]):
    """Ask a person a question whose answer is validated as ``T``.

    Return this from a node annotated ``-> Human[T]``.  The compiler creates a
    ``PendingQuestion`` with ``resolution_schema`` derived from ``T``; once the
    question is resumed, an automatic bridge validates the answer and emits a
    typed ``T`` artifact for downstream nodes.
    """

    def __init__(
        self,
        question: str,
        *,
        kind: str = "general",
        notes: Mapping[str, object] | None = None,
        id: str | None = None,
    ) -> None:
        if not question:
            raise ValueError("Human question must be a non-empty string")
        self.question = question
        self.kind = kind
        self.notes: dict[str, object] = dict(notes or {})
        self.id = id

    def __repr__(self) -> str:
        return f"Human({self.question!r}, kind={self.kind!r})"


class Outbox(Generic[TModel]):
    """A typed outbox intent whose payload is ``T``.

    The compiler creates a ``PendingAction`` (idempotent by
    ``idempotency_key``) committed in the same patch as the rest of the node's
    result.  The runtime's configured ``dispatcher`` performs the external I/O;
    the node function itself never does side-effectful I/O.
    """

    def __init__(
        self,
        payload: TModel,
        *,
        kind: str | None = None,
        idempotency_key: str,
        id: str | None = None,
    ) -> None:
        if not idempotency_key:
            raise ValueError("Outbox idempotency_key must be non-empty")
        self.payload = payload
        self.kind = kind
        self.idempotency_key = idempotency_key
        self.id = id

    def __repr__(self) -> str:
        return (
            f"Outbox({self.payload!r}, kind={self.kind!r}, "
            f"idempotency_key={self.idempotency_key!r})"
        )


class Deletion(BaseModel):
    """Content-free system artifact recording an ordinary ``Deleted[T]``.

    Unlike ``Tombstone`` (created by ``Context.erase`` to prove payload removal
    after purging history/relations), this marker records a normal delete: the
    deleted artifact's history and relations may still exist, while ``Deletion``
    keeps the deletion act, reason and content address alive as a typed state
    artifact that provenance can point to.
    """

    TYPE_ID: ClassVar[str] = "reactifact.deletion"

    artifact_id: str
    artifact_type: str
    version: int
    content_hash: str
    reason: str = ""


register_type(Deletion, type_id=Deletion.TYPE_ID)


class Deleted(Generic[TModel]):
    """Typed result that removes an existing artifact from active state.

    ``target`` is the artifact handle or its id. The node compiler emits a
    ``Delete`` operation plus an idempotent ``Deletion`` marker (stable id per
    target version/content) in the same patch. If the target is already absent,
    the result is a no-op.
    """

    def __init__(
        self,
        target: Artifact[TModel] | str,
        *,
        reason: str = "",
    ) -> None:
        if not isinstance(target, (Artifact, str)):
            raise TypeError(
                "Deleted target must be an Artifact handle or an artifact id string"
            )
        if isinstance(target, str) and not target:
            raise ValueError("Deleted target id must be non-empty")
        self.target = target
        self.reason = reason

    def __repr__(self) -> str:
        return f"Deleted({self.target!r}, reason={self.reason!r})"


class Updated(Generic[TModel]):
    """Optimistic update of an existing artifact version.

    Return this from a node annotated ``-> Updated[T]``: the node compiler
    emits an update for ``id`` with ``expected_version``, so a concurrent writer
    that moved the artifact triggers ``ArtifactConflict`` instead of silently
    overwriting it.
    """

    def __init__(
        self,
        data: TModel,
        *,
        id: str,
        expected_version: int | None = None,
    ) -> None:
        if not isinstance(data, BaseModel):
            raise TypeError("Updated data must be a Pydantic model")
        if not id:
            raise ValueError("Updated id must be non-empty")
        self.data = data
        self.id = id
        self.expected_version = expected_version

    def __repr__(self) -> str:
        return (
            f"Updated({self.data!r}, id={self.id!r}, "
            f"expected_version={self.expected_version!r})"
        )


__all__ = ["Deleted", "Deletion", "Human", "Linked", "Outbox", "Updated"]
