"""Flow — the clean node-first authoring package.

`reactifact.flow` owns the single typed-port authoring object (`Flow`), its
ports/nodes/type registry and typed result primitives (`Linked`, `Human`,
`Outbox`, `Deleted`, `Deletion`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .annotations import Unscoped
from .primitives import Deleted, Deletion, Human, Linked, Outbox, Updated
from .stage import FlowStage

if TYPE_CHECKING:
    from .flow import (
        AnyOfPort,
        DeletionEvent,
        Flow,
        InputPort,
        NodeHandle,
        Port,
        TypeInfo,
        TypeRegistry,
    )

__all__ = [
    "AnyOfPort",
    "Deleted",
    "Deletion",
    "DeletionEvent",
    "Flow",
    "FlowStage",
    "Human",
    "InputPort",
    "Linked",
    "NodeHandle",
    "Outbox",
    "Port",
    "TypeInfo",
    "TypeRegistry",
    "Unscoped",
    "Updated",
]

_GRAPH_EXPORTS = {
    "AnyOfPort",
    "DeletionEvent",
    "Flow",
    "FlowStage",
    "InputPort",
    "NodeHandle",
    "Port",
    "TypeInfo",
    "TypeRegistry",
}


def __getattr__(name: str) -> Any:
    if name in _GRAPH_EXPORTS:
        from . import flow

        return getattr(flow, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
