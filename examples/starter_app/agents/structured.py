"""`agent` mode: one typed structured LLM step, wired as a normal Flow."""

from __future__ import annotations

from reactifact.flow.legacy import Flow
from reactifact.recipes import llm_step

from ..models import AnswerBody, Question

STRUCTURED_FLOW = Flow(name="starter-structured")
_ANSWER = llm_step(
    "Answer the user's question in one short sentence.",
    consumes=Question,
    produces=AnswerBody,
    name="answer",
)
STRUCTURED_FLOW.node(_ANSWER)
STRUCTURED_FLOW.start(_ANSWER).finish(_ANSWER)

__all__ = ["STRUCTURED_FLOW"]
