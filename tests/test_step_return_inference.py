"""Return annotations as the output contract (FastAPI-style)."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from reactifact import (
    DERIVED_FROM,
    Artifact,
    Context,
    Drop,
    Edit,
    Emit,
    Ensure,
    Step,
    step,
)
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Note(BaseModel):
    text: str


@step(select=Question)
def inferred(question: Question) -> Answer:
    return Answer(text=question.text)


@step(select=Question)
def pair(question: Question) -> tuple[Answer, Note]:
    return Answer(text=question.text), Note(text=question.text.upper())


@step(select=Question)
def many(question: Question) -> list[Note]:
    return [Note(text="a"), Note(text="b")]


def run(steps: list, seed: str = "hi") -> Context:
    context = Context()
    context.create(Question(text=seed), id="q")
    Runtime(context, steps=steps).run()
    return context


def test_produces_rejects_optional_and_union_types():
    with pytest.raises(TypeError, match="artifact type"):
        Step(produces=Answer | None)
    with pytest.raises(TypeError, match="artifact type"):
        Step(produces=(Answer | None,))


def test_optional_return_annotation_still_infers_the_model():
    @step(select=Question)
    def maybe(question: Question) -> Answer | None:
        return None

    assert maybe.produces == (Answer,)
    assert maybe.artifact_type is Answer


def test_produces_accepts_an_empty_create_contract():
    assert Step(produces=()).produces == ()
    assert Step(produces=(Answer, Note)).produces == (Answer, Note)


def test_return_annotation_is_the_output_contract():
    assert inferred.produces == (Answer,)
    assert pair.produces == (Answer, Note)
    assert many.produces == (Note,)
    assert inferred.once is True
    assert inferred.provenance == DERIVED_FROM


def test_tuple_return_creates_every_artifact():
    context = run([pair])
    assert context.latest(Answer) is not None
    assert context.latest(Note) is not None


def test_list_return_creates_every_item():
    context = run([many])
    assert [note.data.text for note in context.list_artifacts(Note)] == ["a", "b"]


def test_inferred_return_is_idempotent_for_the_same_trigger():
    context = run([inferred])
    first = context.latest(Answer)
    assert first is not None

    context.touch("q")
    Runtime(context, steps=[inferred]).run()
    answers = context.list_artifacts(Answer)
    assert len(answers) == 1
    assert answers[0].id == first.id


def test_inferred_step_links_its_inputs_by_default():
    context = run([inferred])
    answer = context.latest(Answer)
    assert answer is not None
    assert [a.id for a in context.related(answer.id, DERIVED_FROM)] == ["q"]


# --- return-style instructions --------------------------------------------- #


def test_emit_and_ensure_infer_their_created_type():
    @step
    def emit_answer(question: Question) -> Emit[Answer]:
        return Emit(Answer(text=question.text), id="answer:emit")

    @step
    def ensure_note(question: Question) -> Ensure[Note]:
        return Ensure(Note(text=question.text), id="note:ensure")

    assert emit_answer.produces == (Answer,)
    assert ensure_note.produces == (Note,)


def test_edit_and_drop_infer_no_creates():
    @step
    def edit_question(question: Artifact[Question]) -> Edit:
        return Edit(question, text="changed")

    @step
    def drop_question(question: Artifact[Question]) -> Drop:
        return Drop(question)

    assert edit_question.produces == ()
    assert drop_question.produces == ()


def test_class_step_infers_produces_from_run_return_annotation():
    from reactifact import Step

    class InferredStep(Step):
        async def run(self, question: Question) -> Answer:
            return Answer(text=question.text)

    assert InferredStep().produces == (Answer,)


def test_missing_return_and_produces_is_a_clear_error():
    with pytest.raises(TypeError, match="produces"):

        @step
        def broken(question: Question):
            return Answer(text=question.text)


def test_bare_ensure_names_the_generic_in_the_error():
    with pytest.raises(TypeError, match=r"Bare `Ensure` cannot infer"):

        @step
        def broken(question: Question) -> Ensure:
            return Ensure(Note(text=question.text), id="note:broken")
