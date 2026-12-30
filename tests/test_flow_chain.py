"""`Flow.chain` / `FlowStage.chain` typed linear wiring sugar."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from reactifact import Flow, FlowStage, NodeHandle


class Question(BaseModel):
    text: str


class Draft(BaseModel):
    text: str


class Reviewed(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def extract(question: Question) -> Draft:
    return Draft(text=question.text.strip())


async def review(draft: Draft) -> Reviewed:
    return Reviewed(text=draft.text.upper())


def compose(reviewed: Reviewed) -> Answer:
    return Answer(text=f"ok:{reviewed.text}")


def test_flow_chain_auto_wires_typed_linear_steps() -> None:
    flow = Flow("chain")
    question = flow.input(Question)
    out = flow.chain(question, extract, review, compose)
    assert isinstance(out, NodeHandle)
    assert out.name == "compose"
    flow.output(out)
    assert [group.name for group in flow.groups] == ["extract", "review", "compose"]

    result = flow.run(Question(text="  hi "))
    answer = result.latest(Answer)
    assert answer is not None
    assert answer.data.text == "ok:HI"


def test_flow_chain_accepts_premounted_handle_with_extra_inputs() -> None:
    flow = Flow("chain-extra")
    question = flow.input(Question)

    def review_with_question(draft: Draft, question: Question) -> Reviewed:
        return Reviewed(text=f"{question.text}:{draft.text}")

    review_node = flow.node(
        review_with_question,
        inputs={"question": question.readonly()},
        name="custom-review",
    )
    out = flow.chain(question, extract, review_node, compose)
    flow.output(out)

    result = flow.run(Question(text="hello"))
    answer = result.latest(Answer)
    assert answer is not None
    assert answer.data.text == "ok:hello:hello"


def test_flow_stage_chain_mounts_nodes_in_stage() -> None:
    flow = Flow("stage-chain")
    question = flow.input(Question)
    with flow.stage("work") as stage:
        assert isinstance(stage, FlowStage)
        out = stage.chain(question, extract, review, compose)
        assert stage.nodes == ("extract", "review", "compose")
    flow.output(out)
    assert [s.name for s in flow.stages] == ["work"]

    result = flow.run(Question(text="staged"))
    answer = result.latest(Answer)
    assert answer is not None and answer.data.text == "ok:STAGED"


def test_flow_chain_rejects_missing_or_ambiguous_steps() -> None:
    flow = Flow("errors")
    question = flow.input(Question)
    with pytest.raises(ValueError, match="at least one step"):
        flow.chain(question)
    with pytest.raises(TypeError, match="source must be a port or NodeHandle"):
        flow.chain(object(), extract)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="steps must be callables or NodeHandles"):
        flow.chain(question, 42)  # type: ignore[arg-type]

    def ambiguous(first: Draft, second: Draft) -> Reviewed:
        return Reviewed(text=first.text + second.text)

    def needs_answer(answer: Answer) -> Reviewed:
        return Reviewed(text=answer.text)

    draft_node = flow.node(extract, inputs={"question": question}, name="extract")
    with pytest.raises(TypeError, match="matching unbound parameters: first, second"):
        flow.chain(draft_node, ambiguous)
    assert [group.name for group in flow.groups] == ["extract"]
    with pytest.raises(TypeError, match="matching unbound parameters: none"):
        flow.chain(question, needs_answer)
    assert [group.name for group in flow.groups] == ["extract"]

    def already_bound(draft: Draft) -> Reviewed:
        return Reviewed(text=draft.text)

    bound_review = flow.node(already_bound, inputs={"draft": draft_node}, name="bound")
    # Its only compatible input is already bound, so chain must not overwrite it.
    with pytest.raises(TypeError, match="matching unbound parameters: none"):
        flow.chain(draft_node, bound_review)


def test_flow_chain_rejects_foreign_handles_and_stage_level_flow_calls() -> None:
    flow = Flow("one")
    question = flow.input(Question)
    other = Flow("other")
    other_question = other.input(Question)

    with pytest.raises(TypeError, match="belongs to another flow"):
        flow.chain(other_question, extract)
    other_node = other.node(
        extract, inputs={"question": other_question}, name="extract"
    )
    with pytest.raises(TypeError, match="belongs to another flow"):
        flow.chain(question, other_node)

    staged = Flow("staged")
    staged_question = staged.input(Question)
    with staged.stage("one") as stage:
        stage.node(extract, inputs={"question": staged_question}, name="extract")
    with pytest.raises(ValueError, match="declares stages"):
        staged.chain(staged_question, review)
