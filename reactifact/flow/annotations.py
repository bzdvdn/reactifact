"""Typed Flow annotation helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class Scope:
    """Correlation scope for typed inputs: `Scope("query_id")` or owner-aware."""

    field: str
    owner: type[BaseModel] | None = None
    key: Callable[[BaseModel], Any] | None = None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Unscoped:
    """Read an artifact across scopes/turns for one node parameter.

    Use as ``Annotated[History | None, Unscoped()]`` on a ``Flow.node``
    parameter when the node should see matching artifacts outside the node's
    current correlation scope.
    """


__all__ = ["Scope", "Unscoped"]
