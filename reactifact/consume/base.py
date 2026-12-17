"""The declarative consume contract and its simple factories."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Generic

from pydantic import BaseModel
from typing_extensions import TypeVar

from ..artifacts import Artifact, ArtifactType
from ..events import EventType
from ..selector import Condition, Selector
from ..triggers import Trigger

_T = TypeVar("_T", bound=BaseModel, default=Any)


class Consume(Selector, Generic[_T]):
    """Describes the consumed artifact type, condition and triggering events.

    Advanced runtime spec: authoring code uses `on=Select[...]` (or a bare
    artifact type), and `Select.to_consume()` builds this internally. The
    class stays importable for advanced conditions and fragments.

    All parameters can be set as class attributes (for inheritance)
    or passed to the constructor.

    `wakes` (default `True`): whether this `Consume` also contributes to the
    agent's `triggers` (`Group.matches()` — does the agent run at all).
    `False` means "read this as input, but don't wake up on it" — e.g. an
    agent that should run when a `Question` arrives but also wants the
    existing `ConversationHistory` as input, without re-running once per
    history artifact. For the *declarative* style (`consumes`/`produces`,
    the common case), this covers the one real reason to decouple "what
    wakes me" from "what I read" without reaching for `Group`'s separate
    `triggers=` override. `triggers=` itself still exists and is not
    deprecated — it's the only option for the *imperative* style (an `Group`
    subclass that overrides `run()` directly and has no `consumes` at all to
    attach a condition to; see `Group.triggers`'s own docstring).

    `include_subclasses` (default `False`): wake on artifacts whose type is a
    subclass of `artifact_type`, not only the exact type — the declarative
    form of a marker base / protocol base (`Consume(ChatMessage,
    include_subclasses=True)` fires for `UserQuery` and `Answer`). `collect()`
    already reads by `issubclass` (`Context.list_artifacts`), so the flag only
    affects triggering. Opt-in so an agent subscribed to both a base and a
    concrete type never wakes twice for the same event.

    `debounce` (default `False`): when several events in the same
    generation would each independently wake this agent via this `Consume`
    (a fan-out step creating five `Evidence` artifacts in one commit, five
    separate `ARTIFACT_CREATED` events), collapse them into a single run
    instead of five — the fifth (last) event is what the runtime happens to
    pass as `event`, but a debounced produce should read `inputs`
    (collected fresh from `Context` regardless of which event triggered the
    run) rather than rely on `event` for "what changed", since that's
    exactly the information debouncing discards. See
    `Runtime._arun_once_impl` for where the collapsing actually happens —
    `Consume`/`Trigger` only carry the flag, they don't implement it, since
    collapsing needs to compare *other* events in the same drained batch,
    which is Runtime-level state neither of them has access to.
    """

    # Match `Selector`'s mutable attribute types (generic constructor params
    # stay on `__init__`/factories; narrow attribute overrides are unsound).
    artifact_type: ArtifactType | None
    condition: Callable[[Artifact[Any]], bool] | None
    wakes: bool = True
    debounce: bool = False
    #: Whether this input must exist before the step can run. Collections and
    #: optional (`T | None`) typed inputs are not requirements.
    required: bool = True
    #: Whether the typed parameter is a collection (`list[T]`). Kept on the
    #: runtime spec so contracts/wiring can tell `list[T]` from `T | None`.
    collection: bool = False

    def __init__(
        self,
        artifact_type: type[_T] | None = None,
        condition: Callable[[Artifact[_T]], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
        *,
        wakes: bool | None = None,
        debounce: bool | None = None,
        required: bool | None = None,
        collection: bool | None = None,
        include_subclasses: bool | None = None,
        cross_turn: bool | None = None,
    ):
        super().__init__(
            artifact_type,
            condition,
            event_types,
            include_subclasses=include_subclasses,
            cross_turn=cross_turn,
        )
        self.wakes = wakes if wakes is not None else self.__class__.wakes
        self.debounce = debounce if debounce is not None else self.__class__.debounce
        self.required = required if required is not None else self.__class__.required
        self.collection = (
            collection if collection is not None else self.__class__.collection
        )
        if self.debounce and not self.wakes:
            raise ValueError(
                "Consume(debounce=True, wakes=False) is meaningless: debounce "
                "only collapses repeat wake-ups, and wakes=False means this "
                "Consume never wakes the agent in the first place"
            )

    @classmethod
    def on_create(  # type: ignore[override]
        cls, artifact_type: type[_T], **kwargs: Any
    ) -> Consume[_T]:
        """Wake when an artifact is created."""
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_CREATED,),
            **kwargs,
        )

    @classmethod
    def on_update(  # type: ignore[override]
        cls, artifact_type: type[_T], **kwargs: Any
    ) -> Consume[_T]:
        """Wake when an artifact is updated."""
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_UPDATED,),
            **kwargs,
        )

    @classmethod
    def on_stale(  # type: ignore[override]
        cls, artifact_type: type[_T], **kwargs: Any
    ) -> Consume[_T]:
        """Wake when an artifact is marked stale."""
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_STALE,),
            **kwargs,
        )

    @classmethod
    def by_field(  # type: ignore[override]
        cls,
        artifact_type: type[_T],
        field: str,
        value: Any,
        **kwargs: Any,
    ) -> Consume[_T]:
        """Wake on one field equality."""
        return cls(
            artifact_type,
            condition=Condition.equals(field, value),
            **kwargs,
        )

    @classmethod
    def by_status(  # type: ignore[override]
        cls, artifact_type: type[_T], status: str, **kwargs: Any
    ) -> Consume[_T]:
        """Wake on `status == value`."""
        return cls.by_field(artifact_type, "status", status, **kwargs)

    @classmethod
    def on_delete(cls, artifact_type: type[_T], **kwargs: Any) -> Consume[_T]:
        """Wake when an artifact is deleted."""
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_DELETED,),
            **kwargs,
        )

    def to_triggers(self) -> list[Trigger]:
        """Converts into a list of triggers for automatic reaction.

        Empty when `wakes=False` — this `Consume` still feeds
        `Group._collect_inputs()`, it just never causes `Group.matches()`
        to fire on its own.
        """
        if not self.wakes:
            return []
        return [
            Trigger(
                event_type,
                self.artifact_type,
                self.condition,
                debounce=self.debounce,
                include_subclasses=self.include_subclasses,
            )
            for event_type in self.event_types
        ]

    @classmethod
    def by_base(
        cls,
        artifact_type: type[_T],
        event_types: Sequence[EventType] = (
            EventType.ARTIFACT_CREATED,
            EventType.ARTIFACT_UPDATED,
        ),
        *,
        wakes: bool = True,
        debounce: bool = False,
    ) -> Consume[_T]:
        """Creates a Consume that also wakes on subclasses of `artifact_type`.

        Sugar for `Consume(artifact_type, include_subclasses=True)` — e.g. a
        marker base `ChatMessage` with concrete `UserQuery`/`Answer` artifacts.
        """
        return cls(
            artifact_type,
            event_types=event_types,
            wakes=wakes,
            debounce=debounce,
            include_subclasses=True,
        )


__all__ = ["Consume"]
