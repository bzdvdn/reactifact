"""Flow — the clean node-first authoring package.

`reactifact.flow` owns the new single authoring object (`Flow`), its node
runtime contract (`BaseNode`) and the typed result primitives (`Linked`,
`Human`, `Outbox`, `Deleted`, `Deletion`).  The old `Pipeline`/`Step`/`Group`
surface is kept temporarily while recipes, tools, docs and tests migrate; this
package is the canonical new-model surface.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .groups import NodeGroup
from .nodes import BaseNode
from .primitives import Deleted, Deletion, Human, Linked, Outbox

if TYPE_CHECKING:
    from .flow import Flow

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


def __getattr__(name: str) -> Any:
    if name == "Flow":
        from .flow import Flow

        return Flow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
