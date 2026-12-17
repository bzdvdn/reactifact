"""Stable model module referenced by the 0.40 storage compatibility fixtures."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Consume
from reactifact._group import Group
from reactifact._step import Ensure, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(produces=Answer)
async def answer_question(question: Artifact[Question]) -> Ensure[Answer]:
    return Ensure(Answer(text=question.data.text.upper()), id=f"answer:{question.id}")


ANSWER_GROUP = Group(
    Group("answerer", steps=[answer_question]),
    on=[Consume(Question)],
)
