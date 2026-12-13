"""Transport-neutral chat frames and their wire kinds."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel


#: The frame kinds of the canonical chat (start / progress / tool / terminal).
class ChatEventKind(StrEnum):
    SESSION = "session"
    STATUS = "status"
    TOOL = "tool"
    MESSAGE = "message"


class ChatEvent(BaseModel):
    """One frame of a chat turn, transport-neutral.

    `kind` is the wire contract of the canonical chat:
    ``session`` (start), ``status`` (progress announcement), ``tool``
    (tool lifecycle) or ``message`` (terminal reply). `data` carries the
    `ProgressEvent.data` payload (tool, phase, source, count, …) and
    `source_kind` preserves the original progress kind (`agent`, `status`,
    custom). Rename frames on the wire with
    `reactifact.web.create_chat_router(event_names=…)` — don't fork the router.
    """

    kind: ChatEventKind
    session_id: str = ""
    message: str = ""
    waiting: bool = False
    payload: dict[str, Any] = {}
    data: dict[str, Any] = {}
    source_kind: str = ""


def _fallback_payload(fallback_reply: str) -> dict[str, Any]:
    """The honest terminal payload when a turn crashed (§59)."""
    return {"reply": fallback_reply, "waiting": False, "error": True}


__all__ = ["ChatEvent", "ChatEventKind"]
