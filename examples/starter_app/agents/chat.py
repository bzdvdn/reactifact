"""The starter chat agent: one typed question -> one reply artifact."""

from __future__ import annotations

from reactifact import Artifact, LLMProvider
from reactifact.flow.legacy import Flow
from reactifact.structured import llm_reply

from ..models import ChatReply, Question

#: Shown when no provider is configured or a call fails — never a fake answer.
OFFLINE_REPLY = (
    "No model configured. Set OPENROUTER_API_KEY, or OPENAI_BASE_URL + "
    "OPENAI_API_KEY, in examples/starter_app/.env — or use the offline "
    "'rag' mode, which still cites your documents."
)

CHAT_FLOW = Flow(name="starter-chat")


@CHAT_FLOW.node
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


CHAT_FLOW.start(chat_reply).finish(chat_reply)

__all__ = ["CHAT_FLOW", "OFFLINE_REPLY", "chat_reply"]
