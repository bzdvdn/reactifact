"""Deprecated compatibility package for `reactifact.group`.

New code should import from `reactifact` or `reactifact.group`; this package
keeps old `reactifact.agent` imports working.
"""

from __future__ import annotations

from ..group import (
    Agent,
    Group,
    HITLToolAgent,
    HITLToolGroup,
    StepReaction,
    ToolUseAgent,
    ToolUseGroup,
    normalize_agents,
    normalize_groups,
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
