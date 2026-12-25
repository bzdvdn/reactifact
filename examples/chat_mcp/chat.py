"""Typed chat flow over the example catalog."""

from __future__ import annotations

from pathlib import Path

from reactifact import Chat, Flow, RunConfig
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.session import SessionStore
from reactifact.tracing import Tracer

from .catalog import CATALOG
from .models import ChatQuestion, ChatReply
from .tracing import CHAT_SCOPE


async def answer_chat(question: ChatQuestion) -> ChatReply:
    """A deterministic chat node over the same catalog as the MCP tools."""
    matches = CATALOG.search(question.text)
    if matches:
        item_id, description = matches[0]
        return ChatReply(text=f"Catalog match — {item_id}: {description}")
    return ChatReply(text=f"Chat echo — {question.text}")


def build_chat_flow() -> Flow:
    flow = Flow(name="chat-mcp-chat")
    question = flow.input(ChatQuestion)
    reply = flow.node(
        answer_chat,
        inputs={"question": question},
        name="answer-chat",
    )
    flow.output(reply)
    return flow


def build_chat(*, session_db: Path, tracer: Tracer) -> Chat:
    """Compiles the flow and opens a session-backed chat scoped to `chat`."""
    return (
        build_chat_flow()
        .compile()
        .chat(
            store=SessionStore(SQLiteKVBackend(str(session_db))),
            config=RunConfig(workspace_id=CHAT_SCOPE, tracer=tracer),
        )
    )
