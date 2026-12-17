"""Starter-app agents: the chat capability and its reusable pipeline."""

from reactifact import Group, Pipeline

from ..models import ChatReply, Question
from .chat import OFFLINE_REPLY, chat_reply

#: The chat shape: one agent, typed seed and answer.
CHAT_PIPELINE = Pipeline(
    seed_type=Question,
    answer_type=ChatReply,
    name="starter-chat",
)
CHAT_PIPELINE.on(Question, chat_reply, name="chat")

__all__ = ["CHAT_PIPELINE", "OFFLINE_REPLY", "chat_reply"]
