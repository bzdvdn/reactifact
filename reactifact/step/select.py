"""`Select`: how a typed step input is selected from the context."""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Self, cast

from ..artifacts import Artifact, ArtifactKey, ArtifactType
from ..consume.base import Consume
from ..events import EventType
from ..selector import Condition, Selector, describe_condition
from .annotations import When


@dataclass(frozen=True)
class SelectSpec:
    """A stable, serializable description of one selected input."""

    artifact: str
    mode: str = "auto"
    events: tuple[str, ...] = ()
    condition: str = ""
    condition_data: dict[str, Any] | None = None
    include_subclasses: bool = False
    unscoped: bool = False
    idempotent: bool = False
    after_delete: bool = False
    read_only: bool = False
    gate: bool = True

    @property
    def kind(self) -> str:
        """Compatibility label for the old `ReadSpec.kind`."""
        if self.read_only:
            return "read_only"
        if self.idempotent:
            return "idempotent"
        if self.after_delete:
            return "delete"
        return "read"


@dataclass(frozen=True)
class Select(Selector):
    """Input-selection metadata for `Annotated[T, Select...]`.

    `Select` never wakes an agent by itself: the agent's `consumes` owns
    waking. It only answers "which artifacts of this type should the parameter
    receive, and on which lifecycle events". The annotation supplies the type:

        policy: Annotated[Doc, Select.by_field("kind", "policy")]

    A plain annotation keeps the default: latest same-scope artifact for a
    single value, every same-scope artifact for `list[T]`.
    """

    #: Internal/programmatic override; annotations normally supply the type.
    artifact_type: ArtifactType | None = None
    mode: str = "auto"
    condition: Condition | Callable[[Artifact[Any]], bool] | None = None
    event_types: Sequence[EventType] = (
        EventType.ARTIFACT_CREATED,
        EventType.ARTIFACT_UPDATED,
    )
    include_subclasses: bool = False
    cross_turn: bool = False
    idempotent_key: ArtifactKey[Any] | None = None
    id_of: Callable[[Artifact[Any]], str | None] | None = None
    deleted_type: ArtifactType | None = None
    label: str = ""
    gate: bool = True
    base_consume: Consume | None = None

    # -- selection mode ---------------------------------------------------- #

    @classmethod
    def latest(cls) -> Self:
        """The latest matching artifact (the default for a scalar input)."""
        return cls(mode="latest")

    @classmethod
    def all(cls) -> Self:
        """Every matching artifact (the default for `list[...]`)."""
        return cls(mode="all")

    # -- conditions -------------------------------------------------------- #

    @classmethod
    def by_field(cls, *args: Any, **kwargs: Any) -> Self:
        """Match one model field by equality.

        Canonical: `Select.by_field("kind", "policy")`. The internal form
        `Select.by_field(ArtifactType, "kind", "policy")` is also accepted.
        """
        artifact_type, field, value = _split_field_args(args)
        return cls(
            artifact_type=artifact_type,
            condition=Condition.equals(field, value),
            **kwargs,
        )

    @classmethod
    def by_status(cls, *args: Any, **kwargs: Any) -> Self:
        """Match `status == value` (optionally with an artifact type)."""
        if len(args) == 2:
            artifact_type, value = args
        elif len(args) == 1:
            artifact_type, value = None, args[0]
        else:
            raise TypeError("Select.by_status takes (value) or (type, value)")
        return cls(
            artifact_type=artifact_type,
            condition=Condition.equals("status", value),
            **kwargs,
        )

    @classmethod
    def where(cls, *args: Any, **kwargs: Any) -> Self:
        """Match every supplied condition."""
        artifact_type = None
        if args and isinstance(args[0], type):
            artifact_type, args = args[0], args[1:]
        condition = args[0] if len(args) == 1 else Condition.all_of(*args)
        return cls(
            artifact_type=artifact_type,
            condition=condition,
            **kwargs,
        )

    def when(
        self: Any,
        condition: Condition | Callable[[Any], bool] | None = None,
    ) -> Select:
        """Attach/replace the selection condition.

        Works both as a constructor, `Select.when(pred)`, and on an existing
        selection, `Select(...).when(pred)` (which keeps the base selection).
        A plain callable receives the artifact's `.data` (like `When`); pass a
        `Condition` for a declarative predicate over the artifact.
        """
        if condition is None:
            base = Select()
            condition = cast("Condition | Callable[[Any], bool]", self)
        else:
            base = cast("Select", self)
        resolved = condition if isinstance(condition, Condition) else When(condition)
        return replace(base, condition=resolved)

    # -- lifecycle --------------------------------------------------------- #

    @classmethod
    def on_create(cls, artifact_type: ArtifactType | None = None) -> Self:  # type: ignore[override]
        return cls(
            artifact_type=artifact_type,
            event_types=(EventType.ARTIFACT_CREATED,),
        )

    @classmethod
    def on_update(cls, artifact_type: ArtifactType | None = None) -> Self:  # type: ignore[override]
        return cls(
            artifact_type=artifact_type,
            event_types=(EventType.ARTIFACT_UPDATED,),
        )

    @classmethod
    def after_delete(cls, artifact_type: ArtifactType | None = None) -> Self:
        """Select a delete event; the deleted artifact has no data.

        Annotate the parameter as `Event` (or `Artifact[Any] | None` for the
        trigger) and pass the deleted type here:
        `Annotated[Event, Select.after_delete(Scratch)]`.
        """
        return cls(
            artifact_type=artifact_type,
            event_types=(EventType.ARTIFACT_DELETED,),
            deleted_type=artifact_type,
        )

    # -- idempotency / scope ---------------------------------------------- #

    @classmethod
    def idempotent(
        cls,
        artifact_type: ArtifactType | ArtifactKey[Any],
        *,
        id_of: Callable[[Artifact[Any]], str | None] | None = None,
        **kwargs: Any,
    ) -> Self:
        """Select only while the derived target id is absent."""
        from ..consume import IdempotentConsume

        if isinstance(artifact_type, ArtifactKey):
            key = artifact_type
            consume = IdempotentConsume(
                key.artifact_type, id_of=key.from_artifact, **kwargs
            )
        else:
            if id_of is None:
                consume = IdempotentConsume(artifact_type, **kwargs)
            else:
                consume = IdempotentConsume(artifact_type, id_of=id_of, **kwargs)
        return cls.from_consume(consume)

    @classmethod
    def data_only(cls) -> Self:
        """A data input that never acts as a per-step trigger."""
        return cls(gate=False)

    def read_only(self) -> Self:
        """Keep this selection but never let it gate the step."""
        return replace(self, gate=False)

    def unscoped(self) -> Self:
        """Read the type across every turn, not only the step's scope."""
        return replace(self, cross_turn=True)

    @classmethod
    def join(cls, *args: Any, **kwargs: Any) -> Self:
        """Select a correlated group of artifacts (internal form)."""
        from ..consume import JoinConsume

        return cls.from_consume(JoinConsume(*args, **kwargs))

    @classmethod
    def correlated(cls, *args: Any, **kwargs: Any) -> Self:
        """Select a custom correlated group (internal form)."""
        from ..consume import CorrelatedConsume

        return cls.from_consume(CorrelatedConsume(*args, **kwargs))

    def subclasses(self, include: bool = True) -> Self:
        """Include subclasses of the annotation type."""
        return replace(self, include_subclasses=include)

    # -- runtime views ----------------------------------------------------- #

    def resolved_type(self, annotation_type: ArtifactType | None = None) -> Any:
        if self.deleted_type is not None:
            return self.deleted_type
        if self.idempotent_key is not None:
            return self.idempotent_key.artifact_type
        return self.artifact_type or annotation_type

    def to_consume(self, artifact_type: ArtifactType | None = None) -> Consume:
        """Build the runtime selection contract for one typed input."""
        if self.base_consume is not None:
            if self.base_consume.cross_turn == self.cross_turn:
                return self.base_consume
            clone = copy.copy(self.base_consume)
            clone.cross_turn = self.cross_turn
            return clone
        if self.idempotent_key is not None:
            from ..consume import IdempotentConsume

            return IdempotentConsume(
                self.idempotent_key.artifact_type,
                id_of=self.idempotent_key.from_artifact,
                cross_turn=self.cross_turn,
            )
        resolved = self.resolved_type(artifact_type)
        if resolved is None:
            raise TypeError("Select needs an annotated artifact type")
        if self.deleted_type is not None or self.id_of is not None:
            from ..consume import IdempotentConsume

            if self.id_of is not None:
                return IdempotentConsume(resolved, id_of=self.id_of)
            return Consume(
                resolved,
                condition=self.condition,
                event_types=self.event_types,
                include_subclasses=self.include_subclasses,
                cross_turn=self.cross_turn,
            )
        return Consume(
            resolved,
            condition=self.condition,
            event_types=self.event_types,
            include_subclasses=self.include_subclasses,
            wakes=self.gate,
            cross_turn=self.cross_turn,
        )

    def collect(self, context: Any) -> list[Artifact[Any]]:
        """Collect matching artifacts (compatibility with `Selector`)."""
        if self.base_consume is not None:
            return self.base_consume.collect(context)
        return super().collect(context)

    def matches(self, artifact: Artifact[Any]) -> bool:
        if self.base_consume is not None:
            return self.base_consume.matches(artifact)
        return super().matches(artifact)

    @classmethod
    def from_consume(cls, consume: Consume) -> Self:
        """Build metadata from an explicit/internal selection contract."""
        from ..consume import IdempotentConsume

        deleted = (
            consume.artifact_type
            if tuple(consume.event_types) == (EventType.ARTIFACT_DELETED,)
            else None
        )
        if isinstance(consume, IdempotentConsume):
            return cls(
                artifact_type=consume.artifact_type,
                condition=consume.condition,
                event_types=tuple(consume.event_types),
                include_subclasses=consume.include_subclasses,
                id_of=consume.id_of,
                base_consume=consume,
                gate=consume.wakes,
                cross_turn=consume.cross_turn,
                deleted_type=deleted,
            )
        return cls(
            artifact_type=consume.artifact_type,
            condition=consume.condition,
            event_types=tuple(consume.event_types),
            include_subclasses=consume.include_subclasses,
            base_consume=consume,
            gate=consume.wakes,
            cross_turn=consume.cross_turn,
            deleted_type=deleted,
        )

    def describe(self, artifact_type: ArtifactType | None = None) -> SelectSpec:
        """A stable description for contracts, UIs and diagnostics."""
        resolved = self.resolved_type(artifact_type)
        condition = self.condition
        condition_data = (
            condition.to_dict() if isinstance(condition, Condition) else None
        )
        return SelectSpec(
            artifact=getattr(resolved, "__name__", str(resolved)),
            mode=self.mode,
            events=tuple(str(event) for event in self.event_types),
            condition=describe_condition(condition),
            condition_data=condition_data,
            include_subclasses=bool(self.include_subclasses),
            unscoped=self.cross_turn,
            idempotent=self.idempotent_key is not None or self.id_of is not None,
            after_delete=self.deleted_type is not None,
            read_only=not self.gate,
            gate=self.gate,
        )


def _split_field_args(args: tuple[Any, ...]) -> tuple[Any, str, Any]:
    if len(args) == 3:
        return args[0], args[1], args[2]
    if len(args) == 2:
        return None, args[0], args[1]
    raise TypeError("Select.by_field takes (field, value) or (type, field, value)")


__all__ = ["Select", "SelectSpec"]
