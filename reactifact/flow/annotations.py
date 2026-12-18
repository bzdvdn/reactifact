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


__all__ = ["Scope"]
