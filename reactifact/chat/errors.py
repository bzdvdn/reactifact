"""Chat-layer errors."""

from __future__ import annotations


class ChatConfigError(RuntimeError):
    """A static configuration error (bad agent/memory wiring), not a bad turn.

    `Chat.stream()` keeps degrading *transient* failures (store down,
    reply hook crash) to `fallback_reply`; a bad `ChatMemory`, agent list or
    resource factory is a deployment bug and is raised instead, so a web layer
    reports it once with the real message rather than showing a fake answer.
    """


__all__ = ["ChatConfigError"]
