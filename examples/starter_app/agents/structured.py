"""`agent` mode: one typed structured LLM call, wired as a normal Flow."""

from __future__ import annotations

from reactifact import Flow, LLMProvider
from reactifact.structured import structured_llm

from ..models import AnswerBody, Question


async def answer(question: Question, llm: LLMProvider) -> AnswerBody | None:
    return await structured_llm(
        llm,
        schema=AnswerBody,
        system="Answer the user's question in one short sentence.",
        user=question.text,
    )


flow = Flow(name="starter-structured")
_question = flow.input(Question)
_answer = flow.node(answer, inputs={"question": _question}, name="answer")
flow.output(_answer.case(AnswerBody))

#: The starter structured-output flow (compatibility name used by the app).
STRUCTURED_FLOW = flow

__all__ = ["STRUCTURED_FLOW", "answer", "flow"]
