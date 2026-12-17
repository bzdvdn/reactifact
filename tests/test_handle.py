"""`Pipeline.agent` and returnable `Handle[T]` inference."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Artifact, Consume, Context, Handle, PendingQuestion
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact._step import Emit, step
from reactifact.interaction import Ask
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def run(ctx: Context, agent: Group) -> None:
    asyncio.run(Runtime(ctx, groups=[agent]).arun())


def test_pipeline_agent_accepts_a_step_and_returns_the_agent():
    @step
    def answer(question: Question) -> Answer:
        return Answer(text=question.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    agent = pipeline.on([Consume(Question)], answer, name="answer")

    assert isinstance(agent, Group)
    assert agent.name == "answer"
    assert pipeline.groups == [agent]


def test_pipeline_agent_accepts_a_group():
    @step
    def first(question: Question) -> Answer:
        return Answer(text=question.text)

    @step
    def second(answer: Answer) -> Answer:
        return Answer(text=answer.text.upper())

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    agent = pipeline.on(
        [Consume(Question), Consume(Answer)],
        Group(steps=[first, second], name="flow"),
    )

    assert agent.steps == [first, second]
    assert pipeline.groups == [agent]


def test_pipeline_agent_infers_on_for_a_single_input_step():
    @step
    def answer(question: Question) -> Answer:
        return Answer(text=question.text)

    group = Pipeline().mount(answer)[0]

    assert group.consumes[0].artifact_type is Question


def test_returned_handle_infers_its_created_type_and_is_not_recreated():
    @step
    def ask(question: Question) -> Handle[PendingQuestion]:
        return Ask("Deploy to production?", kind="approval").apply()

    assert ask.produces == (PendingQuestion,)

    ctx = Context()
    ctx.create(Question(text="deploy"))
    run(ctx, Group(steps=[ask], on=[Consume(Question)], name="ask"))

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
        Group(steps=[ask_and_reply], on=[Consume(Question)], name="ask"),
    )

    assert ctx.has_pending_question()
    assert ctx.latest(Answer).data.text == "waiting"
