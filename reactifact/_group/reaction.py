"""`StepReaction`: one step plus the events that wake it inside a group.

`Group.on=` is the group's collective wake contract; a `StepReaction` narrows
one step inside that group without putting the condition back onto the `Step`.
The group still wakes on the union of its contracts, and each step runs only
when the triggering artifact matches its own `on=`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .._step.core import Step
from ..consume import Consume


class StepReaction:
    """A step paired with its own wake contract inside a `Group`.

    Use it for a multi-step group whose steps react to different artifacts:

    ```python
    research = Group(
        steps=[
            StepReaction(scout, on=Select[ResearchTurn].by_field("domain", "rag")),
            StepReaction(verify, on=Evidence),
        ],
        name="research",
    )
    ```

    `Group.on=` stays the group-level wake contract. When it is omitted and
    every step is a `StepReaction`, the group wakes on the union of their
    contracts. The step itself stays pure: its typed parameters are reads,
    while `on=` decides when it runs.
    """

    __slots__ = ("_step", "_on", "_consumes")

    def __init__(self, step: Step, on: Any) -> None:
        if not isinstance(step, Step):
            raise TypeError(
                f"StepReaction.step must be a Step, got {type(step).__name__}"
            )
        specs = Step._normalize_on(on)
        if not specs:
            raise TypeError(
                "StepReaction.on needs at least one artifact type, Select[T] or Consume"
            )
        self._step = step
        self._on = on
        self._consumes = tuple(specs)

    @property
    def step(self) -> Step:
        """The wrapped step (the original instance, not a copy)."""
        return self._step

    @property
    def on(self) -> Any:
        """The authored wake contract (artifact type, `Select[T]`, `Consume`)."""
        return self._on

    @property
    def consumes(self) -> tuple[Consume, ...]:
        """The normalized runtime consume specs for this reaction."""
        return self._consumes

    def build(self) -> Step:
        """The step copy wired with this reaction's gate contract."""
        return self._step._with_gate(self._consumes)

    def __repr__(self) -> str:
        return f"StepReaction({self._step.name!r}, on={self._consumes!r})"


def normalize_reactions(
    units: Sequence[Any] | None,
) -> list[Step] | None:
    """Flatten `steps=[...]` units into steps, applying `StepReaction` gates."""
    if units is None:
        return None
    steps: list[Step] = []
    for unit in units:
        if isinstance(unit, StepReaction):
            steps.append(unit.build())
        elif isinstance(unit, Step):
            steps.append(unit)
        else:
            raise TypeError(
                f"Group steps must be Step or StepReaction, got {type(unit).__name__}"
            )
    return steps


__all__ = ["StepReaction", "normalize_reactions"]
