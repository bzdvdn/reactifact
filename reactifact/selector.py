"""Shared artifact/event selection for `Read` and `Consume`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import Enum
from typing import Any, Self

from .artifacts import Artifact, ArtifactType
from .context import Context
from .events import EventType


@dataclass(frozen=True)
class Condition:
    """A small, introspectable predicate tree over an artifact.

    Plain callables keep working; the tree is the declarative form that
    contracts and UIs can describe (`status == "ready"`, `a and not b`):

        Condition.equals("status", "ready")
        Condition.all_of(Condition.exists("reviewer"), status_ready)
        Condition.not_(Condition.equals("kind", "draft"))
    """

    op: str
    field_name: str | None = None
    value: Any = None
    children: tuple[Condition, ...] = ()
    label: str = ""
    fn: Callable[[Artifact[Any]], bool] | None = dataclass_field(
        default=None, repr=False, compare=False
    )

    def __call__(self, artifact: Artifact[Any]) -> bool:
        if self.op == "eq":
            return bool(self._field(artifact) == self.value)
        if self.op == "ne":
            return bool(self._field(artifact) != self.value)
        if self.op == "in":
            return bool(self._field(artifact) in self.value)
        if self.op == "not_in":
            return bool(self._field(artifact) not in self.value)
        if self.op == "exists":
            return self._field(artifact) is not None
        if self.op == "all":
            return all(child(artifact) for child in self.children)
        if self.op == "any":
            return any(child(artifact) for child in self.children)
        if self.op == "not":
            return not self.children[0](artifact)
        if self.op == "predicate":
            if self.fn is None:
                raise TypeError("predicate Condition has no callable")
            return bool(self.fn(artifact))
        raise ValueError(f"unknown Condition op {self.op!r}")

    def _field(self, artifact: Artifact[Any]) -> Any:
        if self.field_name is None:
            raise TypeError(f"Condition({self.op!r}) needs a field")
        return getattr(artifact.data, self.field_name, None)

    def describe(self) -> str:
        if self.op == "eq":
            return f"{self.field_name} == {_render(self.value)}"
        if self.op == "ne":
            return f"{self.field_name} != {_render(self.value)}"
        if self.op == "in":
            return f"{self.field_name} in {_render(self.value)}"
        if self.op == "not_in":
            return f"{self.field_name} not in {_render(self.value)}"
        if self.op == "exists":
            return f"{self.field_name} exists"
        if self.op == "all":
            return " and ".join(f"({child.describe()})" for child in self.children)
        if self.op == "any":
            return " or ".join(f"({child.describe()})" for child in self.children)
        if self.op == "not":
            return f"not ({self.children[0].describe()})"
        if self.op == "predicate":
            if self.label:
                return self.label
            name = getattr(self.fn, "__name__", "")
            return name if name and name != "<lambda>" else "predicate"
        return self.op

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.op}
        if self.field_name is not None:
            payload["field"] = self.field_name
        if self.value is not None:
            payload["value"] = _jsonable(self.value)
        if self.children:
            payload["children"] = [child.to_dict() for child in self.children]
        if self.label:
            payload["label"] = self.label
        if self.op == "predicate" and self.fn is not None:
            name = getattr(self.fn, "__name__", "")
            if name and name != "<lambda>":
                payload["name"] = name
        return payload

    @classmethod
    def equals(cls, field_name: str, value: Any) -> Condition:
        return cls("eq", field_name, value)

    @classmethod
    def not_equals(cls, field_name: str, value: Any) -> Condition:
        return cls("ne", field_name, value)

    @classmethod
    def in_(cls, field_name: str, values: Any) -> Condition:
        return cls("in", field_name, values)

    @classmethod
    def not_in(cls, field_name: str, values: Any) -> Condition:
        return cls("not_in", field_name, values)

    @classmethod
    def exists(cls, field_name: str) -> Condition:
        return cls("exists", field_name)

    @classmethod
    def all_of(
        cls, *conditions: Condition | Callable[[Artifact[Any]], bool]
    ) -> Condition:
        return cls("all", children=tuple(_as_condition(item) for item in conditions))

    @classmethod
    def any_of(
        cls, *conditions: Condition | Callable[[Artifact[Any]], bool]
    ) -> Condition:
        return cls("any", children=tuple(_as_condition(item) for item in conditions))

    @classmethod
    def not_(cls, condition: Condition | Callable[[Artifact[Any]], bool]) -> Condition:
        return cls("not", children=(_as_condition(condition),))

    @classmethod
    def predicate(
        cls,
        fn: Callable[[Artifact[Any]], bool],
        *,
        label: str = "",
    ) -> Condition:
        return cls("predicate", label=label, fn=fn)


def _as_condition(
    value: Condition | Callable[[Artifact[Any]], bool],
) -> Condition:
    return value if isinstance(value, Condition) else Condition.predicate(value)


def _render(value: Any) -> str:
    if isinstance(value, Enum):
        return f"{type(value).__name__}.{value.name}"
    if isinstance(value, (list, tuple, set, frozenset)):
        return "[" + ", ".join(_render(item) for item in value) + "]"
    return repr(value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return repr(value)


def describe_condition(value: Any) -> str:
    """A stable human label for a condition callable (no memory addresses)."""
    if value is None:
        return ""
    describe = getattr(value, "describe", None)
    if callable(describe):
        try:
            return str(describe())
        except Exception:  # noqa: BLE001 — a custom describe must not break contracts
            pass
    name = getattr(value, "__name__", "")
    if name and name != "<lambda>":
        return name
    if name == "<lambda>":
        return "lambda"
    return type(value).__name__


class Selector:
    """Selects artifacts by type, condition and lifecycle event.

    `Read` and `Consume` share this part. `Consume` adds `wakes`/`debounce`
    and turns the selection into `Trigger`s.
    """

    artifact_type: ArtifactType | None = None
    condition: Callable[[Artifact[Any]], bool] | None = None
    event_types: Sequence[EventType] = (
        EventType.ARTIFACT_CREATED,
        EventType.ARTIFACT_UPDATED,
    )
    include_subclasses: bool = False
    #: Read across turns instead of only within the step's scope.
    cross_turn: bool = False

    def __init__(
        self,
        artifact_type: ArtifactType | None = None,
        condition: Callable[[Artifact[Any]], bool] | None = None,
        event_types: Sequence[EventType] | None = None,
        *,
        include_subclasses: bool | None = None,
        cross_turn: bool | None = None,
    ) -> None:
        self.artifact_type = artifact_type or self.__class__.artifact_type
        if self.artifact_type is None:
            raise ValueError(
                "artifact_type must be provided either as a class attribute "
                "or a constructor argument"
            )
        self.condition = (
            condition if condition is not None else self.__class__.condition
        )
        self.event_types = list(
            event_types if event_types is not None else self.__class__.event_types
        )
        self.include_subclasses = (
            include_subclasses
            if include_subclasses is not None
            else self.__class__.include_subclasses
        )
        self.cross_turn = (
            cross_turn if cross_turn is not None else self.__class__.cross_turn
        )

    def matches(self, artifact: Artifact[Any]) -> bool:
        """Whether an artifact satisfies this selector's condition."""
        return self.condition is None or self.condition(artifact)

    def collect(self, context: Context) -> list[Artifact[Any]]:
        """Artifacts matching this selector, in context order."""
        return [
            artifact
            for artifact in context.list_artifacts(self.artifact_type)
            if self.matches(artifact)
        ]

    @classmethod
    def on_create(cls, artifact_type: ArtifactType, **kwargs: Any) -> Self:
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_CREATED,),
            **kwargs,
        )

    @classmethod
    def on_update(cls, artifact_type: ArtifactType, **kwargs: Any) -> Self:
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_UPDATED,),
            **kwargs,
        )

    @classmethod
    def on_stale(cls, artifact_type: ArtifactType, **kwargs: Any) -> Self:
        return cls(
            artifact_type,
            event_types=(EventType.ARTIFACT_STALE,),
            **kwargs,
        )

    @classmethod
    def by_field(
        cls,
        artifact_type: ArtifactType,
        field: str,
        value: Any,
        **kwargs: Any,
    ) -> Self:
        return cls(
            artifact_type,
            condition=Condition.equals(field, value),
            **kwargs,
        )

    @classmethod
    def by_status(
        cls,
        artifact_type: ArtifactType,
        status: str,
        **kwargs: Any,
    ) -> Self:
        return cls.by_field(artifact_type, "status", status, **kwargs)

    @classmethod
    def where(
        cls,
        artifact_type: ArtifactType,
        predicate: Condition | Callable[[Artifact[Any]], bool],
        **kwargs: Any,
    ) -> Self:
        return cls(artifact_type, condition=_as_condition(predicate), **kwargs)


__all__ = ["Condition", "Selector", "describe_condition"]
