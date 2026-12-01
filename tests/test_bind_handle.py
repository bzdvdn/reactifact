"""`Pipeline.bind` and returnable `Handle[T]` inference."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Agent,
    Artifact,
    Consume,
    Context,
    Emit,
    Handle,
    PendingQuestion,
    Pipeline,
    step,
)
from reactifact.interaction import Ask
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def run(ctx: Context, binding: Agent) -> None:
    asyncio.run(Runtime(ctx, agents=[binding]).arun())


def test_pipeline_bind_accepts_a_step_and_returns_the_binding():
    @step
    def answer(question: Question) -> Answer:
        return Answer(text=question.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    binding = pipeline.agent(answer, consumes=[Consume(Question)], name="answer")

    assert isinstance(binding, Agent)
    assert binding.name == "answer"
    assert pipeline.agents == [binding]


def test_pipeline_bind_accepts_a_group():
    @step
    def first(question: Question) -> Answer:
        return Answer(text=question.text)

    @step
    def second(answer: Answer) -> Answer:
        return Answer(text=answer.text.upper())

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    binding = pipeline.agent(
        steps=[first, second],
        consumes=[Consume(Question), Consume(Answer)],
        name="flow",
    )

    assert binding.steps == [first, second]
    assert pipeline.agents == [binding]


def test_pipeline_bind_requires_consumes_for_a_step():
    @step
    def answer(question: Question) -> Answer:
        return Answer(text=question.text)

    with pytest.raises(TypeError, match="consumes"):
        Pipeline().agent(answer)


def test_returned_handle_infers_its_created_type_and_is_not_recreated():
    @step
    def ask(question: Question) -> Handle[PendingQuestion]:
        return Ask("Deploy to production?", kind="approval").apply()

    assert ask.produces == (PendingQuestion,)

    ctx = Context()
    ctx.create(Question(text="deploy"))
    run(ctx, Agent(steps=[ask], consumes=[Consume(Question)], name="ask"))

    assert ctx.has_pending_question()
    assert len(ctx.list_artifacts(PendingQuestion)) == 1


def test_handle_can_be_combined_with_other_return_instructions():
    @step
    def ask_and_reply(
        question: Artifact[Question],
    ) -> tuple[Handle[PendingQuestion], Emit[Answer]]:
        asked = Ask("Approve?", kind="approval", id=f"ask:{question.id}").apply()
        return (
            asked,
            Emit(
                Answer(text="waiting"),
                id=f"answer:{question.id}",
                links=(("about", asked),),
            ),
        )

    assert ask_and_reply.produces == (PendingQuestion, Answer)

    ctx = Context()
    ctx.create(Question(text="deploy"), id="q")
    run(
        ctx,
        Agent(steps=[ask_and_reply], consumes=[Consume(Question)], name="ask"),
    )

    assert ctx.has_pending_question()
    assert ctx.latest(Answer).data.text == "waiting"
