"""Deprecated alias module for `reactifact.group.group`."""

from __future__ import annotations

from ..group.group import (
    Agent,
    Group,
    begin_produce_runs,
    end_produce_runs,
    normalize_agents,
    normalize_groups,
    produce_runs,
)

__all__ = [
    "Agent",
    "Group",
    "begin_produce_runs",
    "end_produce_runs",
    "normalize_agents",
    "normalize_groups",
    "produce_runs",
]
