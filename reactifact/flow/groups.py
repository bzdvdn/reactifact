"""NodeGroup — a scheduling / atomic-commit / policy unit for BaseNodes.

The new Flow model exposes groups only when several nodes intentionally share
a wake contract, policy or commit.  Internally this subclasses the scheduler's
Group implementation; during the recipes/tools migration the constructor also
accepts the legacy positional-name/``steps=`` spelling used inside library
recipes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ..events import Event
from ..group import Group


class NodeGroup(Group):
    """A named set of ``BaseNode`` objects with shared wake and policy."""

    def __init__(
        self,
        unit: Any | None = None,
        *,
        nodes: Sequence[Any] | None = None,
        steps: Sequence[Any] | None = None,
        on: Any | None = None,
        name: str | None = None,
        retry: Any = None,
        timeout: float | None = None,
        fallback: Any = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        triggers: Any | None = None,
        wakes: bool | Callable[[Event, Any], bool] | None = None,
    ) -> None:
        if nodes is not None and steps is not None:
            raise TypeError("NodeGroup takes nodes= or steps=, not both")
        members = nodes if nodes is not None else steps
        kwargs: dict[str, Any] = {
            "name": name,
            "on": on,
            "retry": retry,
            "timeout": timeout,
            "fallback": fallback,
            "fallback_on": fallback_on,
            "fallback_skip": fallback_skip,
            "priority": priority,
            "concurrency_limit": concurrency_limit,
            "capabilities": capabilities,
            "triggers": triggers,
            "wakes": wakes,
        }
        if members is not None:
            kwargs["steps"] = list(members)
        super().__init__(unit, **kwargs)

    @property
    def nodes(self) -> tuple[Any, ...]:
        """The member ``BaseNode`` objects (canonical new-model name)."""
        return tuple(self.steps or ())


__all__ = ["NodeGroup"]
