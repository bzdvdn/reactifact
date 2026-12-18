"""Stable input-selection description used by contracts and wiring views."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SelectSpec:
    """A stable, serializable description of one selected input."""

    artifact: str
    mode: str = "auto"
    events: tuple[str, ...] = ()
    condition: str = ""
    condition_data: dict[str, Any] | None = None
    include_subclasses: bool = False
    unscoped: bool = False
    idempotent: bool = False
    after_delete: bool = False
    read_only: bool = False
    gate: bool = True
    gate_source: str = ""
    debounce: bool = False
    required: bool = True
    collection: bool = False

    @property
    def kind(self) -> str:
        if self.read_only:
            return "read_only"
        if self.idempotent:
            return "idempotent"
        if self.after_delete:
            return "delete"
        return "read"


__all__ = ["SelectSpec"]
