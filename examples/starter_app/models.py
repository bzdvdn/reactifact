"""Wire + artifact models for the starter app."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AskMode = Literal["agent", "rag", "tools"]


class AskRequest(BaseModel):
    mode: AskMode = "rag"
    question: str


class AskResponse(BaseModel):
    mode: AskMode
    text: str
    sources: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    message: str
    session_id: str = "default"


class ChatResponse(BaseModel):
    session_id: str
    reply: str


class Question(BaseModel):
    """Seed artifact shared by the three ask pipelines and chat."""

    text: str
    session_id: str = ""


class AnswerBody(BaseModel):
    """Structured output for the `agent` mode."""

    text: str


class Doc(BaseModel):
    """A materialized knowledge source for the RAG pipeline."""

    text: str
    locator: str = ""
    title: str = ""


class RagAnswer(BaseModel):
    text: str
    sources: list[str] = Field(default_factory=list)


class ChatReply(BaseModel):
    """The artifact the chat produce writes; the assistant returns its text."""

    text: str
