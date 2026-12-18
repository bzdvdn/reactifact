"""Native runtime scheduling units and normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def normalize_groups(
    *,
    steps: Sequence[Any] | None = None,
    groups: Sequence[Any] | None = None,
) -> list[Any]:
    """Normalize ``steps``/``groups`` into scheduling units.

    Native compiled groups implement the runtime unit protocol directly. An
    object exposing ``as_units()`` (a flow or definition) expands eagerly.
    """
    result: list[Any] = []

    def add_unit(unit: Any, *, allow_step: bool) -> None:
        if _is_unit(unit):
            result.append(unit)
            return
        groups_attr = getattr(unit, "groups", None)
        if groups_attr is not None and not hasattr(unit, "matching_triggers"):
            if callable(groups_attr):
                groups_attr = groups_attr()
            for item in groups_attr:
                add_unit(item, allow_step=False)
            return
        source = getattr(unit, "as_units", None)
        if callable(source):
            expanded = source()
            if not isinstance(expanded, Sequence):
                raise TypeError(
                    f"{type(unit).__name__}.as_units() must return a sequence of "
                    f"groups, got {type(expanded).__name__}"
                )
            for item in expanded:
                add_unit(item, allow_step=False)
            return
        if not allow_step:
            raise TypeError(
                "groups= accepts a Group/runtime unit or an object with .as_units(), "
                f"got {type(unit).__name__}"
            )
        # A raw node/step wrapped in an implicit group of one.
        result.append(_wrap_step(unit))

    for step in steps or ():
        if _is_unit(step):
            raise TypeError(
                "steps= accepts a Step/node, not a group; pass groups=[...]"
            )
        add_unit(step, allow_step=True)
    for unit in groups or ():
        add_unit(unit, allow_step=False)
    return result


def _is_unit(value: Any) -> bool:
    from ..flow.compiled import CompiledGroup

    return isinstance(value, CompiledGroup) or (
        hasattr(value, "steps")
        and hasattr(value, "run")
        and hasattr(value, "matching_triggers")
        and not hasattr(value, "gate_specs")
    )


def _wrap_step(step: Any) -> Any:
    from ..flow.compiled import CompiledGroup, CompiledNode

    if isinstance(step, (list, tuple)):
        raise TypeError("steps= accepts one node per entry")
    if isinstance(step, CompiledNode):
        gate = step.gate_specs()
        return CompiledGroup(step, consumes=list(gate or ()))
    if callable(step):
        name = (
            getattr(step, "name", None)
            or getattr(step, "__name__", None)
            or type(step).__name__
        )
        node = CompiledNode(step, name=str(name))
        return CompiledGroup(node, consumes=list(node.gate_specs() or ()))
    raise TypeError(
        f"steps= expects a compiled/callable Flow node, got {type(step).__name__}"
    )


__all__ = ["normalize_groups"]
