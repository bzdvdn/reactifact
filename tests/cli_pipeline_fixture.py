"""A tiny Pipeline for `reactifact run` tests."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Pipeline, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(select=Question)
def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount([answer])


def build_pipeline() -> Pipeline:
    """A zero-argument factory, like an app's DI-aware `build_pipeline()`."""
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount([answer])
    return pipeline
