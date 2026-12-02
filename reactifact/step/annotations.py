"""Step annotations: Latest, Scope and When."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin

from pydantic import BaseModel

from ..artifacts import Artifact
from ..selector import Condition, describe_condition


class Latest:
    """Read the latest same-scope artifact without collecting it as an input.

    Use it as metadata: `Annotated[T, Latest()]`. This keeps the parameter type
    as `T` for type checkers; neither this marker nor the parameter is added to
    the step's inputs or triggers.
    """


def is_latest_metadata(annotation: Any) -> bool:
    """Whether an `Annotated[...]` carries a `Latest` marker."""
    if get_origin(annotation) is not Annotated:
        return False
    return any(
        isinstance(meta, Latest) or meta is Latest for meta in get_args(annotation)[1:]
    )


@dataclass(frozen=True, slots=True)
class Unscoped:
    """`Annotated[T, Unscoped()]` — read T across every turn, not just this scope.

    A step's `scope` (e.g. `TURN_SCOPE`) filters its typed artifact inputs to
    artifacts carrying the trigger's correlation value. History is the common
    exception: a follow-up step often needs *all* earlier answers, not only the
    current turn's. `Unscoped()` turns that filter off for one parameter:

        async def run(
            self,
            question: Question,
            answers: Annotated[list[Artifact[Answer]], Unscoped()],
        ) -> None: ...

    Use it with `list[T]` for data and `list[Artifact[T]]` for handles.
    """

    pass


@dataclass(frozen=True, slots=True)
class Scope:
    """Correlation scope for typed inputs.

    `Scope("query_id")` is the string shorthand. `Scope("question_id",
    owner=Question)` also matches `Question` by artifact id: the trigger's
    `question_id` IS the Question artifact id, so the owner itself has no
    duplicated field.
    """

    field: str
    owner: type[BaseModel] | None = None
    key: Callable[[BaseModel], Any] | None = None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class When:
    """`Annotated[T, When(predicate)]` — a condition on an input artifact.

    `predicate` receives the artifact's `data` (the typed model), matching
    `Consume.condition`'s wrapper-level callable. In a `consumes` declaration or
    a typed `run()` parameter it becomes a `Consume(T, condition=...)`.
    """

    predicate: Callable[[Any], bool] | Condition

    def __call__(self, artifact: Artifact[Any]) -> bool:
        if isinstance(self.predicate, Condition):
            return self.predicate(artifact)
        return bool(self.predicate(artifact.data))

    def describe(self) -> str:
        return describe_condition(self.predicate)
