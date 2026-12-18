"""A tiny typed Flow for `reactifact run` tests."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


def _build() -> Flow:
    flow = Flow("cli")
    question = flow.input(Question)
    reply = flow.node(answer, inputs={"question": question}, name="answer")
    flow.output(reply)
    return flow


pipeline = _build()


def build_pipeline() -> Flow:
    """A zero-argument factory, like an app's DI-aware `build_pipeline()`."""
    return _build()
