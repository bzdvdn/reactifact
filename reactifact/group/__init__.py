"""Canonical group package: the authoring and scheduling unit."""

from __future__ import annotations

from .group import (
    Agent,
    Group,
    normalize_agents,
    normalize_groups,
)
from .tool import (
    HITLToolAgent,
    HITLToolGroup,
    ToolUseAgent,
    ToolUseGroup,
)

__all__ = [
    "Agent",
    "Group",
    "HITLToolAgent",
    "HITLToolGroup",
    "ToolUseAgent",
    "ToolUseGroup",
    "normalize_agents",
    "normalize_groups",
]
