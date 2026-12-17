"""The starter chat agent: one typed question -> one reply artifact."""

from __future__ import annotations

from reactifact import Artifact, Flow, LLMProvider
from reactifact.structured import llm_reply

from ..models import ChatReply, Question

#: Shown when no provider is configured or a call fails — never a fake answer.
OFFLINE_REPLY = (
    "No model configured. Set OPENROUTER_API_KEY, or OPENAI_BASE_URL + "
    "OPENAI_API_KEY, in examples/starter_app/.env — or use the offline "
    "'rag' mode, which still cites your documents."
)


async def chat_reply(
    question: Artifact[Question],
    llm: LLMProvider | None,
) -> ChatReply:
    text = await llm_reply(
        llm,
        system="You are a concise, friendly assistant.",
        user=question.data.text,
    )
    return ChatReply(text=text or OFFLINE_REPLY)


flow = Flow(name="starter-chat")
_question = flow.input(Question)
_reply = flow.node(
    chat_reply,
    inputs={"question": _question},
    name="chat_reply",
)
flow.output(_reply)

#: The starter chat flow (compatibility name used by the app).
CHAT_FLOW = flow

__all__ = ["CHAT_FLOW", "OFFLINE_REPLY", "chat_reply", "flow"]
