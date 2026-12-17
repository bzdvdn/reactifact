"""`agent` mode: one typed structured LLM step, wired as a normal Pipeline."""

from __future__ import annotations

from reactifact import Pipeline
from reactifact.recipes import llm_step

from ..models import AnswerBody, Question

STRUCTURED_PIPELINE = Pipeline(
    seed_type=Question,
    answer_type=AnswerBody,
    name="starter-structured",
)
STRUCTURED_PIPELINE.on(
    Question,
    llm_step(
        "Answer the user's question in one short sentence.",
        consumes=Question,
        produces=AnswerBody,
        name="answer",
    ),
    name="structured-answer",
)

__all__ = ["STRUCTURED_PIPELINE"]
