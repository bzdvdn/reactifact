"""Flow authoring package facade (same import path as before)."""

from __future__ import annotations

from .core import Flow
from .ports import AnyOfPort, InputPort, NodeHandle, Port
from .ports import PortLike as PortLike
from .ports import _union_parts as _union_parts
from .registry import DeletionEvent, TypeInfo, TypeRegistry
from .spec import _return_info as _return_info

__all__ = [
    "AnyOfPort",
    "DeletionEvent",
    "InputPort",
    "NodeHandle",
    "Port",
    "TypeInfo",
    "TypeRegistry",
    "Flow",
]
