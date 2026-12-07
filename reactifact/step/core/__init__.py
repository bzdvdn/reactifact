"""Step internals: the `Step` base class, contracts and change instructions.

This package replaces the former ``step/core.py`` module; the import path
``reactifact.step.core`` is unchanged, and private helpers used by
``step.resolve`` are re-exported here.
"""

from __future__ import annotations

from .base import Step
from .inputs import _annotation_types
from .instructions import Drop, Edit, Emit, Ensure, Relate
from .produces import infer_produces, return_uses_change_instruction
from .scope import _scope_field_value, _scope_matches, _scope_value

__all__ = [
    "Drop",
    "Edit",
    "Emit",
    "Ensure",
    "Relate",
    "Step",
    "infer_produces",
    "return_uses_change_instruction",
    "_annotation_types",
    "_scope_field_value",
    "_scope_matches",
    "_scope_value",
]
