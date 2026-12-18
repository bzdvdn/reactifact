"""Stable model module referenced by the 0.40 storage compatibility fixtures."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer_question(question: Artifact[Question]) -> Artifact[Answer]:
    return Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}")


_flow = Flow("storage")
_answer = _flow.node(answer_question, name="answerer")
_flow.output(_answer)
ANSWER_GROUP = _flow.compile(validate=False).groups[0]
