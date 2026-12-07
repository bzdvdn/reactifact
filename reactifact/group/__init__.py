"""Canonical group package: the authoring and scheduling unit."""

from __future__ import annotations

from .group import (
    Agent,
    Group,
    normalize_agents,
    normalize_groups,
)
from .reaction import StepReaction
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
    "StepReaction",
    "ToolUseAgent",
    "ToolUseGroup",
    "normalize_agents",
    "normalize_groups",
]
