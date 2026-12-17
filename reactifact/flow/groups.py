"""NodeGroup — a scheduling / atomic-commit / policy unit for BaseNodes.

The new Flow model exposes groups only when several nodes intentionally share
a wake contract, policy or commit.  Internally this subclasses the scheduler's
Group implementation; during the recipes/tools migration the constructor also
accepts the legacy positional-name/``steps=`` spelling used inside library
recipes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from .._group import Group
from ..context import Context
from ..events import Event
from ..policy import RetryPolicy
from ..triggers import Trigger
from .nodes import BaseNode
from .types import WakeSpec


class NodeGroup(Group):
    """A named set of ``BaseNode`` objects with shared wake and policy."""

    def __init__(
        self,
        unit: str | BaseNode | Group | None = None,
        *,
        nodes: Sequence[BaseNode] | None = None,
        steps: Sequence[BaseNode] | None = None,
        on: WakeSpec | None = None,
        name: str | None = None,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
        fallback: BaseNode | None = None,
        fallback_on: Sequence[type[BaseException]] | None = None,
        fallback_skip: Sequence[type[BaseException]] | None = None,
        priority: int | None = None,
        concurrency_limit: int | None = None,
        capabilities: Sequence[str] | None = None,
        triggers: list[Trigger] | None = None,
        wakes: bool | Callable[[Event, Context | None], bool] | None = None,
    ) -> None:
        if nodes is not None and steps is not None:
            raise TypeError("NodeGroup takes nodes= or steps=, not both")
        members = nodes if nodes is not None else steps
        super().__init__(
            unit,
            triggers,
            priority,
            name=name,
            steps=members,
            on=on,
            wakes=wakes,
            retry=retry,
            timeout=timeout,
            fallback=fallback,
            fallback_on=fallback_on,
            fallback_skip=fallback_skip,
            concurrency_limit=concurrency_limit,
            capabilities=capabilities,
        )

    @property
    def nodes(self) -> tuple[BaseNode, ...]:
        """The member ``BaseNode`` objects (canonical new-model name)."""
        return tuple(cast(BaseNode, step) for step in (self.steps or ()))


__all__ = ["NodeGroup"]
