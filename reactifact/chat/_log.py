"""The logger shared by every `reactifact.chat` module."""

from __future__ import annotations

from ..logging import get_logger

logger = get_logger("reactifact.chat")

__all__ = ["logger"]
