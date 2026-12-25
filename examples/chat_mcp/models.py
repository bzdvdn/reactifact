"""Wire and artifact models for the chat + MCP example."""

from __future__ import annotations

from pydantic import BaseModel


class ChatQuestion(BaseModel):
    """Chat seed artifact; `text` is Chat's default seed field."""

    text: str
    session_id: str = ""


class ChatReply(BaseModel):
    """Terminal chat artifact whose `text` becomes the reply."""

    text: str


class ChatTurnRequest(BaseModel):
    """JSON body for the small `/api/chat` convenience endpoint."""

    message: str
    session_id: str = "demo"
