"""`Select`: how a typed step input is selected from the context."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Generic, Self, overload

from pydantic import BaseModel
from typing_extensions import TypeVar

from ..artifacts import Artifact, ArtifactKey, ArtifactType
from ..consume.base import Consume
from ..consume.correlated import CorrelatedConsume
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
    #: Where the step's gate comes from: `reaction`, `select`, `implicit` or "".
    gate_source: str = ""
    debounce: bool = False
    required: bool = True
    collection: bool = False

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


class TypedSelect:
    """`Select[T]` builder: binds the artifact type once for `on=` filters."""

    __slots__ = ("artifact_type",)

    def __init__(self, artifact_type: ArtifactType) -> None:
        self.artifact_type = artifact_type

    def by_field(self, field: str, value: Any) -> Select:
        return Select.by_field(self.artifact_type, field, value)

    def by_fields(self, fields: Mapping[str, Any]) -> Select:
        return Select.by_fields(self.artifact_type, fields)

    def idempotent(
        self,
        key: ArtifactKey[Any],
        *,
        condition: Condition | Callable[[Any], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
    ) -> Select:
        """React to this type only while the key's target id is absent."""
        return Select(
            artifact_type=self.artifact_type,
            condition=condition,
            event_types=(
                tuple(event_types) if event_types is not None else Select.event_types
            ),
            idempotent_key=key,
        )

    def by_status(self, value: Any) -> Select:
        return Select.by_status(self.artifact_type, value)

    def by_id(self, artifact_id: str) -> Select:
        """Read the artifact with this exact id."""
        return Select.by_id(self.artifact_type, artifact_id)

    def by_key(self, key: ArtifactKey[Any], *values: object) -> Select:
        """Read the artifact whose id the key derives (`AnswerKey(qid)`)."""
        return Select.by_key(self.artifact_type, key, *values)

    def where(self, *conditions: Condition | Callable[[Artifact[Any]], bool]) -> Select:
        return Select.where(self.artifact_type, *conditions)

    def when(self, condition: Condition | Callable[[Any], bool]) -> Select:
        resolved = condition if isinstance(condition, Condition) else When(condition)
        return Select(artifact_type=self.artifact_type, condition=resolved)

    def latest(self) -> Select:
        return Select.latest(self.artifact_type)

    def all(self) -> Select:
        return Select.all(self.artifact_type)

    def on_create(self) -> Select:
        return Select.on_create(self.artifact_type)

    def on_update(self) -> Select:
        return Select.on_update(self.artifact_type)

    def after_delete(self) -> Select:
        return Select.after_delete(self.artifact_type)

    def debounce(self, enabled: bool = True) -> Select:
        """Collapse several matching events into one run."""
        return replace(self.to_select(), debounce_events=enabled)

    def read_only(self, enabled: bool = True) -> Select:
        """Read matching artifacts without letting them wake the group."""
        return replace(self.to_select(), gate=not enabled)

    def subclasses(self, include: bool = True) -> Select:
        """Include subclasses of this artifact type."""
        return replace(self.to_select(), include_subclasses=include)

    def absent(
        self,
        absent_type: ArtifactType,
        *,
        key: Any,
        absent_condition: Any = None,
        condition: Any = None,
        event_types: Sequence[EventType] | None = None,
    ) -> Select:
        """Wake only while `absent_type` is absent for the same key."""
        return self.to_select().absent(
            absent_type,
            key=key,
            absent_condition=absent_condition,
            condition=condition,
            event_types=event_types,
        )

    def to_select(self) -> Select:
        """The plain `Select` for this type (the `.latest()` default)."""
        return Select(artifact_type=self.artifact_type)

    def to_consume(self) -> Consume:
        """The wake/read contract for a bare `Select[T]`."""
        return Consume(self.artifact_type)

    def __repr__(self) -> str:
        return f"Select[{self.artifact_type.__name__}]"


_T = TypeVar("_T", default=Any)
_WhenT = TypeVar("_WhenT", bound=BaseModel, default=Any)


@dataclass(frozen=True, init=False)
class Select(Selector, Generic[_T]):
    """Input-selection metadata for `Annotated[T, Select...]`.

    `Select` never wakes an agent by itself: the agent's `consumes` owns
    waking. It only answers "which artifacts of this type should the parameter
    receive, and on which lifecycle events". The annotation supplies the type:

        policy: Annotated[Doc, Select.by_field("kind", "policy")]

    A plain annotation keeps the default: latest same-scope artifact for a
    single value, every same-scope artifact for `list[T]`.

    `Select[T]` is the canonical spelling and binds the artifact type for a
    standalone wake/read filter:

        Select[Doc].by_field("kind", "policy")

    `Select(Type)` is not supported: the type belongs in `Select[T]`, not in
    the constructor. `Select(artifact_type=...)` remains an internal form.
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
    debounce_events: bool = False
    required: bool = True
    collection: bool = False
    base_consume: Consume | None = None

    def __init__(
        self,
        *args: Any,
        artifact_type: ArtifactType | None = None,
        mode: str = "auto",
        condition: Condition | Callable[[Artifact[Any]], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
        include_subclasses: bool = False,
        cross_turn: bool = False,
        idempotent_key: ArtifactKey[Any] | None = None,
        id_of: Callable[[Artifact[Any]], str | None] | None = None,
        deleted_type: ArtifactType | None = None,
        label: str = "",
        gate: bool = True,
        debounce_events: bool = False,
        required: bool = True,
        collection: bool = False,
        base_consume: Consume | None = None,
    ) -> None:
        if args:
            raise TypeError(
                "Select(Type) is not supported; use Select[Type] "
                "(Select(artifact_type=Type) is internal-only)"
            )
        object.__setattr__(self, "artifact_type", artifact_type)
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "condition", condition)
        object.__setattr__(
            self,
            "event_types",
            tuple(event_types)
            if event_types is not None
            else (EventType.ARTIFACT_CREATED, EventType.ARTIFACT_UPDATED),
        )
        object.__setattr__(self, "include_subclasses", include_subclasses)
        object.__setattr__(self, "cross_turn", cross_turn)
        object.__setattr__(self, "idempotent_key", idempotent_key)
        object.__setattr__(self, "id_of", id_of)
        object.__setattr__(self, "deleted_type", deleted_type)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "gate", gate)
        object.__setattr__(self, "debounce_events", debounce_events)
        object.__setattr__(self, "required", required)
        object.__setattr__(self, "collection", collection)
        object.__setattr__(self, "base_consume", base_consume)

    @classmethod
    def __class_getitem__(cls, artifact_type: ArtifactType) -> TypedSelect:
        return TypedSelect(artifact_type)

    # -- selection mode ---------------------------------------------------- #

    @classmethod
    def latest(cls, artifact_type: ArtifactType | None = None) -> Self:
        """The latest matching artifact (the default for a scalar input)."""
        return cls(artifact_type=artifact_type, mode="latest")

    @classmethod
    def all(cls, artifact_type: ArtifactType | None = None) -> Self:
        """Every matching artifact (the default for `list[...]`)."""
        return cls(artifact_type=artifact_type, mode="all")

    # -- conditions -------------------------------------------------------- #

    @overload
    @classmethod
    def by_field(cls, field: str, value: Any, **kwargs: Any) -> Self: ...

    @overload
    @classmethod
    def by_field(
        cls,
        artifact_type: ArtifactType,
        field: str,
        value: Any,
        **kwargs: Any,
    ) -> Self: ...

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

    @overload
    @classmethod
    def by_fields(cls, fields: Mapping[str, Any], **kwargs: Any) -> Self: ...

    @overload
    @classmethod
    def by_fields(
        cls,
        artifact_type: ArtifactType,
        fields: Mapping[str, Any],
        **kwargs: Any,
    ) -> Self: ...

    @classmethod
    def by_fields(cls, *args: Any, **kwargs: Any) -> Self:
        """Match a mapping of model fields.

        Canonical: `Select.by_fields({"kind": "policy", "status": "ready"})`.
        The internal form `Select.by_fields(ArtifactType, fields)` is also
        accepted.

        A plain value means equality. A `(operator, value)` pair supports
        `!=`, `in`, `not_in` and `exists`.
        """
        artifact_type, fields = _split_fields_args(args)
        conditions = [_field_condition(field, value) for field, value in fields.items()]
        condition = (
            None
            if not conditions
            else conditions[0]
            if len(conditions) == 1
            else Condition.all_of(*conditions)
        )
        return cls(artifact_type=artifact_type, condition=condition, **kwargs)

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

    @overload
    @classmethod
    def by_id(cls, artifact_id: str, **kwargs: Any) -> Self: ...

    @overload
    @classmethod
    def by_id(
        cls, artifact_type: ArtifactType, artifact_id: str, **kwargs: Any
    ) -> Self: ...

    @classmethod
    def by_id(cls, *args: Any, **kwargs: Any) -> Self:
        """Match one exact artifact id.

        Canonical: `Annotated[Answer, Select.by_id("answer:42")]`. The internal
        form `Select.by_id(ArtifactType, "answer:42")` is also accepted.
        """
        artifact_type, artifact_id = _split_id_args(args)
        return cls(
            artifact_type=artifact_type,
            condition=_id_condition(artifact_id),
            **kwargs,
        )

    @overload
    @classmethod
    def by_key(cls, key: ArtifactKey[Any], *values: object, **kwargs: Any) -> Self: ...

    @overload
    @classmethod
    def by_key(
        cls,
        artifact_type: ArtifactType,
        key: ArtifactKey[Any],
        *values: object,
        **kwargs: Any,
    ) -> Self: ...

    @classmethod
    def by_key(cls, *args: Any, **kwargs: Any) -> Self:
        """Match the id an `ArtifactKey` derives.

        `Annotated[Answer, Select.by_key(AnswerKey, qid)]` reads the artifact
        with `AnswerKey(qid)`. The internal form with a leading artifact type
        is also accepted.

        Define the key at module level when the step module uses
        `from __future__ import annotations`: the annotation is evaluated
        later, so a function-local key is not visible to it.
        """
        artifact_type, key, values = _split_key_args(args)
        return cls(
            artifact_type=artifact_type,
            condition=_id_condition(key(*values)),
            **kwargs,
        )

    @overload
    @classmethod
    def where(
        cls,
        *conditions: Condition | Callable[[Artifact[Any]], bool],
        **kwargs: Any,
    ) -> Self: ...

    @overload
    @classmethod
    def where(
        cls,
        artifact_type: ArtifactType,
        *conditions: Condition | Callable[[Artifact[Any]], bool],
        **kwargs: Any,
    ) -> Self: ...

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

    @classmethod
    def when(
        cls: type[Select[_WhenT]],
        predicate: Condition | Callable[[Artifact[_WhenT]], bool],
    ) -> Select[_WhenT]:
        """Construct a selection with one condition.

        `Select.when(pred)` (untyped) and `Select[T].when(pred)` (typed) are
        constructor forms. To combine a condition with another one, use
        `Select.by_fields`/`Select.where`; an existing `Select` instance
        does not expose `.when` (use `where` at construction).
        """
        resolved = predicate if isinstance(predicate, Condition) else When(predicate)
        return cls(condition=resolved)

    def __getattribute__(self, name: str) -> Any:
        if name == "when":
            raise AttributeError(
                "Select.when is a constructor; use Select[T].when(...) or "
                "Select.where(...) for a new selection"
            )
        return super().__getattribute__(name)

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
        """Select only while the derived target id is absent.

        This classmethod form is for an annotated read. For a reaction, use
        `Select[T].idempotent(key)`: it keeps `T` as the observed type and uses
        the key only as the target-id gate.
        """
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

    def debounce(self, enabled: bool = True) -> Self:
        """Collapse several matching events into one run."""
        return replace(self, debounce_events=enabled)

    def with_debounce(self, enabled: bool = True) -> Self:
        """Alias for `debounce()`."""
        return replace(self, debounce_events=enabled)

    def read_only(self, enabled: bool = True) -> Self:
        """Read matching artifacts without letting them wake the group."""
        return replace(self, gate=not enabled)

    def absent(
        self,
        absent_type: ArtifactType,
        *,
        key: Any,
        absent_condition: Callable[[Any], bool] | None = None,
        condition: Callable[[Any], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
    ) -> Self:
        """Wake only while `absent_type` is absent for the same key."""
        from ..consume import AbsentConsume

        if self.artifact_type is None:
            raise TypeError(
                "absent() needs an explicit artifact type: "
                "use Select[Doc].absent(...) or Select(artifact_type=...)"
            )
        consume = AbsentConsume(
            self.artifact_type,
            absent_type=absent_type,
            key=key,
            absent_condition=absent_condition,
            condition=condition,
            event_types=event_types
            or (EventType.ARTIFACT_CREATED, EventType.ARTIFACT_UPDATED),
            debounce=self.debounce_events,
        )
        return self.from_consume(consume)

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
            if (
                self.base_consume.cross_turn == self.cross_turn
                and self.base_consume.wakes == self.gate
                and self.base_consume.debounce == self.debounce_events
            ):
                return self.base_consume
            clone = copy.copy(self.base_consume)
            clone.cross_turn = self.cross_turn
            clone.wakes = self.gate
            clone.debounce = self.debounce_events
            return clone
        if self.idempotent_key is not None:
            from ..consume import IdempotentConsume

            # On a reaction, artifact_type is the type being observed; the key
            # only derives the absent target id. For a plain annotation there
            # is no explicit reaction type, so the key's target is observed.
            trigger_type = self.artifact_type or self.idempotent_key.artifact_type
            return IdempotentConsume(
                trigger_type,
                id_of=self.idempotent_key.from_artifact,
                condition=self.condition,
                event_types=self.event_types,
                wakes=self.gate,
                debounce=self.debounce_events,
                required=self.required,
                include_subclasses=self.include_subclasses,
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
                debounce=self.debounce_events,
                required=self.required,
                include_subclasses=self.include_subclasses,
                cross_turn=self.cross_turn,
            )
        return Consume(
            resolved,
            condition=self.condition,
            event_types=self.event_types,
            debounce=self.debounce_events,
            required=self.required,
            collection=self.collection,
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
                debounce_events=consume.debounce,
                required=getattr(consume, "required", True),
                collection=getattr(consume, "collection", False),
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
            debounce_events=consume.debounce,
            required=getattr(consume, "required", True),
            collection=getattr(consume, "collection", False),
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
            debounce=self.debounce_events,
            required=self.required,
            collection=self.collection,
        )


def _data_condition(
    condition: Condition | Callable[[Artifact[Any]], bool],
) -> Callable[[Any], bool]:
    """Turn an artifact condition into a `CorrelatedConsume` data predicate."""
    if isinstance(condition, When):
        predicate = condition.predicate
        if isinstance(predicate, Condition):
            return lambda data: predicate(Artifact(data))
        return predicate
    if isinstance(condition, Condition):
        return lambda data: condition(Artifact(data))
    return lambda data: bool(condition(Artifact(data)))


def Join(
    *parts: Select | ArtifactType,
    key: Callable[[Any], Any],
    event_types: Sequence[EventType] | None = None,
    debounce: bool = False,
) -> CorrelatedConsume:
    """AND across artifact types: wait until every part exists for one key.

    `on = Join(Select[Doc].by_field(...), Select[Turn].by_field(...),
    key=lambda d: d.thread_id)` gates a step on a correlated group: it runs
    only when every part is present for the same key. Each `Select` contributes
    its type and condition; a bare type contributes just the type.

    This is a `CorrelatedConsume`, so `pipeline.on(Join(...), step)` and
    `StepReaction(step, on=Join(...))` accept it directly. Use it for
    an AND across types; a tuple in `on` stays OR.
    """
    if len(parts) < 2:
        raise ValueError("Join needs at least two artifact types")
    require: list[ArtifactType] = []
    conditions: dict[ArtifactType, Callable[[Any], bool]] = {}
    shared_events: tuple[EventType, ...] | None = None
    for part in parts:
        if isinstance(part, Select):
            if part.artifact_type is None:
                raise TypeError(
                    "Join parts need an explicit artifact type: "
                    "use Select[Doc].by_field(...) or pass the type"
                )
            artifact_type = part.artifact_type
            if part.condition is not None:
                conditions[artifact_type] = _data_condition(part.condition)
            part_events = tuple(part.event_types)
            if shared_events is None:
                shared_events = part_events
            elif shared_events != part_events:
                raise TypeError(
                    "Join parts must agree on event_types; pass event_types= "
                    "explicitly or align the Select lifecycle"
                )
        elif isinstance(part, TypedSelect):
            artifact_type = part.artifact_type
        elif isinstance(part, type):
            artifact_type = part
        else:
            raise TypeError(
                "Join parts must be Select, Select[T] or ArtifactType, got "
                f"{type(part).__name__}"
            )
        if artifact_type in require:
            raise ValueError(f"Join has a duplicate part: {artifact_type.__name__}")
        require.append(artifact_type)
    return CorrelatedConsume(
        key=key,
        require=require,
        require_conditions=conditions or None,
        event_types=event_types
        or shared_events
        or (EventType.ARTIFACT_CREATED, EventType.ARTIFACT_UPDATED),
        debounce=debounce,
    )


def _split_field_args(args: tuple[Any, ...]) -> tuple[Any, str, Any]:
    if len(args) == 3:
        return args[0], args[1], args[2]
    if len(args) == 2:
        return None, args[0], args[1]
    raise TypeError("Select.by_field takes (field, value) or (type, field, value)")


def _split_id_args(args: tuple[Any, ...]) -> tuple[Any, str]:
    if len(args) == 2:
        artifact_type, artifact_id = args
    elif len(args) == 1:
        artifact_type, artifact_id = None, args[0]
    else:
        raise TypeError("Select.by_id takes (id) or (type, id)")
    if not isinstance(artifact_id, str) or not artifact_id:
        raise TypeError("Select.by_id expects a non-empty artifact id string")
    return artifact_type, artifact_id


def _split_key_args(
    args: tuple[Any, ...],
) -> tuple[Any, ArtifactKey[Any], tuple[Any, ...]]:
    if args and isinstance(args[0], ArtifactKey):
        return None, args[0], args[1:]
    if len(args) >= 2 and isinstance(args[1], ArtifactKey):
        return args[0], args[1], args[2:]
    raise TypeError(
        "Select.by_key takes (key, *values) or (type, key, *values) with an ArtifactKey"
    )


def _id_condition(artifact_id: str) -> Condition:
    """A declarative `id == ...` condition with a stable contract label."""
    return Condition.predicate(
        lambda artifact: artifact.id == artifact_id,
        label=f"id == {artifact_id!r}",
    )


def _split_fields_args(
    args: tuple[Any, ...],
) -> tuple[Any, Mapping[str, Any]]:
    if len(args) == 2:
        artifact_type, fields = args
    elif len(args) == 1:
        artifact_type, fields = None, args[0]
    else:
        raise TypeError("Select.by_fields takes (fields) or (type, fields)")
    if not isinstance(fields, Mapping):
        raise TypeError("Select.by_fields expects a mapping of field -> value")
    return artifact_type, fields


def _field_condition(field: str, value: Any) -> Condition:
    """Turn one `by_fields` entry into a declarative `Condition`."""
    if isinstance(value, tuple):
        if len(value) != 2 or not isinstance(value[0], str):
            raise TypeError(
                f'Select.by_fields[{field!r}] operators must be ("op", value) pairs'
            )
        operator, operand = value
        if operator in ("=", "=="):
            return Condition.equals(field, operand)
        if operator in ("!=", "<>"):
            return Condition.not_equals(field, operand)
        if operator == "in":
            return Condition.in_(field, operand)
        if operator in ("not_in", "nin"):
            return Condition.not_in(field, operand)
        if operator == "exists":
            condition = Condition.exists(field)
            return condition if operand else Condition.not_(condition)
        raise TypeError(
            f"Select.by_fields[{field!r}] has unsupported operator {operator!r}; "
            "use =, !=, in, not_in or exists"
        )
    return Condition.equals(field, value)


__all__ = ["Join", "Select", "SelectSpec", "TypedSelect"]


_TypedSelect = TypedSelect
