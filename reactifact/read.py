"""`Read`: the typed input contract of a `Step`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Self

from .artifacts import Artifact, ArtifactKey, ArtifactType
from .consume.base import Consume
from .context import Context
from .events import EventType
from .selector import Condition, Selector, describe_condition


@dataclass(frozen=True)
class ReadSpec:
    """A stable, serializable description of one `Read` input."""

    artifact: str
    kind: str = "read"
    events: tuple[str, ...] = ()
    condition: str = ""
    condition_data: dict[str, Any] | None = None
    include_subclasses: bool = False
    read_only: bool = False


class Read(Selector):
    """An artifact input a step needs before it can run.

    `Read` is deliberately not a `Consume`: it describes which artifacts a
    step needs and on which lifecycle events. Optionality comes from the step
    signature (`T | None`); a missing non-optional input is a
    `MissingInputError`. When an explicit `reads=` list narrows the inputs, a
    typed parameter missing from it is read as a read-only input
    automatically.
    """

    #: Set when this `Read` wraps an advanced `Consume` variant
    #: (`IdempotentConsume`, `JoinConsume`, ...). `to_consume()` returns it.
    _consume: Consume | None = None

    def __init__(
        self,
        artifact_type: ArtifactType | None = None,
        condition: Any | None = None,
        event_types: Any | None = None,
        *,
        include_subclasses: bool | None = None,
    ) -> None:
        super().__init__(
            artifact_type,
            condition,
            event_types,
            include_subclasses=include_subclasses,
        )

    def to_consume(self) -> Consume:
        """Runtime view of this input."""
        if self._consume is not None:
            return self._consume
        return Consume(
            self.artifact_type,
            self.condition,
            self.event_types,
            include_subclasses=self.include_subclasses,
        )

    def collect(self, context: Context) -> list[Artifact[Any]]:
        if self._consume is not None:
            return self._consume.collect(context)
        return super().collect(context)

    @property
    def kind(self) -> str:
        """`read`, `read_only`, `idempotent`, `join`, `correlated`, ..."""
        return self.describe().kind

    @property
    def read_only(self) -> bool:
        """Whether this input is collected without waking the agent."""
        return not self.to_consume().wakes

    def describe(self) -> ReadSpec:
        """A stable description for contracts, UIs and diagnostics."""
        consume = self.to_consume()
        name = type(consume).__name__
        if name == "Consume":
            kind = "read" if consume.wakes else "read_only"
        else:
            kind = name.removesuffix("Consume").lower()
        condition = self.condition or getattr(consume, "condition", None)
        condition_data = (
            condition.to_dict() if isinstance(condition, Condition) else None
        )
        return ReadSpec(
            artifact=getattr(self.artifact_type, "__name__", str(self.artifact_type)),
            kind=kind,
            events=tuple(str(event) for event in self.event_types),
            condition=describe_condition(condition),
            condition_data=condition_data,
            include_subclasses=self.include_subclasses,
            read_only=not consume.wakes,
        )

    @classmethod
    def from_consume(cls, consume: Consume) -> Self:
        read = cls(
            consume.artifact_type,
            consume.condition,
            consume.event_types,
            include_subclasses=consume.include_subclasses,
        )
        read._consume = consume
        return read

    @classmethod
    def idempotent(cls, *args: Any, **kwargs: Any) -> Self:
        """A read that only matches while its derived target id is absent.

        Pass an `ArtifactKey` for a typed target:
        `Read.idempotent(AnswerKey)`, or the legacy
        `Read.idempotent(Answer, id_of=...)`.
        """
        from .consume import IdempotentConsume

        if args and isinstance(args[0], ArtifactKey):
            key = args[0]
            if len(args) > 1 or "id_of" in kwargs:
                raise TypeError(
                    "Read.idempotent(ArtifactKey) does not take another "
                    "artifact_type/id_of argument"
                )
            return cls.from_consume(
                IdempotentConsume(
                    key.artifact_type,
                    id_of=key.from_artifact,
                    **kwargs,
                )
            )
        return cls.from_consume(IdempotentConsume(*args, **kwargs))

    @classmethod
    def join(cls, *args: Any, **kwargs: Any) -> Self:
        """A read over a correlated group of artifacts."""
        from .consume import JoinConsume

        return cls.from_consume(JoinConsume(*args, **kwargs))

    @classmethod
    def correlated(cls, *args: Any, **kwargs: Any) -> Self:
        """A read over a custom correlated group."""
        from .consume import CorrelatedConsume

        return cls.from_consume(CorrelatedConsume(*args, **kwargs))

    @classmethod
    def after_delete(cls, artifact_type: ArtifactType, **kwargs: Any) -> Self:
        """Run this step after an artifact is deleted.

        Deletion has no live artifact to collect: use `event: Event` or
        `trigger: Artifact[Any] | None` in `run()`, never `T`.
        """
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_DELETED,),
            **kwargs,
        )


__all__ = ["Read", "ReadSpec"]
