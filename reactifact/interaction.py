"""Non-data collaborators and return-style interaction instructions.

`Effects` stays the low-level write surface. `Ask`, `Act` and `Resume` are the
high-level instructions for the two things that are not data writes:

* `Ask(...)` poses a question to a person and creates a `PendingQuestion`.
* `Act(...)` records an outbound side-effect intent for the dispatcher.
* `Resume(...)` records the answer on an existing `PendingQuestion`.

They can be returned from a step (the runtime applies them) or applied
explicitly with `.apply()` when the step needs the resulting `Handle` before
commit. `Progress` is the third channel — an ephemeral UI signal that is
neither data nor an effect.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .effects import Effects, Handle, current_effects
from .interrupt import PendingAction, PendingQuestion, QuestionKind, schema_json
from .streaming import ProgressKind


def _active(effects: Effects | None) -> Effects:
    target = effects if effects is not None else current_effects()
    if target is None:
        raise RuntimeError(
            "interaction instructions can only be applied inside a running step; "
            "return the instruction from the step or call .apply() there"
        )
    return target


@dataclass(frozen=True)
class Ask:
    """Create a `PendingQuestion`; return it from a step or call `.apply()`."""

    question: str
    kind: str = QuestionKind.GENERAL
    notes: Mapping[str, Any] | None = None
    schema: Mapping[str, Any] | type | None = None
    id: str | None = None

    def apply(self, effects: Effects | None = None) -> Handle[PendingQuestion]:
        """Apply this instruction to the current (or given) effect slot."""
        target = _active(effects)
        return target.create(
            PendingQuestion(
                question=self.question,
                kind=self.kind,
                notes=dict(self.notes or {}),
                resolution_schema=schema_json(self.schema),
            ),
            id=self.id,
        )


@dataclass(frozen=True)
class Act:
    """Record a `PendingAction`; return it from a step or call `.apply()`."""

    kind: str
    key: str
    payload: Mapping[str, Any] | None = None
    id: str | None = None

    def apply(self, effects: Effects | None = None) -> Handle[PendingAction] | None:
        """Apply this instruction to the current (or given) effect slot."""
        target = _active(effects)
        data = PendingAction(
            kind=self.kind,
            idempotency_key=self.key,
            payload=dict(self.payload or {}),
        )
        return target.create_once(data, id=self.id or f"action:{self.key}")


@dataclass(frozen=True)
class Resume:
    """Record a human answer on an existing `PendingQuestion`."""

    question: Any
    answer: Any

    def apply(self, effects: Effects | None = None) -> None:
        """Apply this instruction to the current (or given) effect slot."""
        target = _active(effects)
        target._resume(self.question, self.answer)


class Progress:
    """Ephemeral progress collaborator: publish UI statuses without `Context`.

    Injected as `progress: Progress` (or by the parameter name `progress`):

        async def run(self, project: Artifact[Project], progress: Progress) -> Edit:
            progress("Считаю смету…")
            ...
            return Edit(project, estimate=estimate)

    It is a thin view over `Context.announce`: immediate, synchronous and a
    no-op without subscribers. `kind` defaults to `ProgressKind.STATUS`;
    `**data` is the payload attached to the `ProgressEvent`.

    This channel is not state: announcements are never committed or replayed.
    When a status must survive, be queried or show up in the run's receipt,
    model it as a status artifact (`recipes.status.StatusMachine`) instead.
    """

    __slots__ = ("_emit",)

    def __init__(self, emit: Any) -> None:
        self._emit = emit

    def __call__(
        self,
        message: str,
        *,
        kind: ProgressKind | str = ProgressKind.STATUS,
        **data: Any,
    ) -> None:
        self._emit(message, kind=kind, **data)


__all__ = ["Act", "Ask", "Progress", "Resume"]
