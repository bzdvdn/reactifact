"""Internal legacy reactive Flow authoring API.

Not part of the public API: kept temporarily so older examples/tests still
run while they migrate to the typed-port Flow in ``reactifact.flow``.
"""

from __future__ import annotations

from ._reactive import Flow
from .groups import NodeGroup
from .nodes import BaseNode
from .primitives import Deleted, Deletion, Human, Linked, Outbox

__all__ = [
    "BaseNode",
    "Deleted",
    "Deletion",
    "Flow",
    "Human",
    "Linked",
    "NodeGroup",
    "Outbox",
]
