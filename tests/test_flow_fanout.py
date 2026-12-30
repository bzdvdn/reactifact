"""`Flow.fanout` / `FlowStage.fanout` typed parallel-branch wiring sugar."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Context, Flow, FlowStage, NodeHandle


class Question(BaseModel):
    text: str


class Policy(BaseModel):
    tag: str


class Draft(BaseModel):
    text: str


class Check(BaseModel):
    tag: str


class Answer(BaseModel):
    text: str


class Alpha(BaseModel):
    text: str


class Beta(BaseModel):
    text: str


class First(BaseModel):
    text: str


class Second(BaseModel):
    text: str


def draft_answer(question: Question) -> Draft:
    return Draft(text=question.text.upper())


def check_answer(question: Question) -> Check:
    return Check(tag=f"ok:{question.text}")


def compose(draft: Draft, check: Check) -> Answer:
    return Answer(text=f"{draft.text}|{check.tag}")


def test_flow_fanout_auto_wires_branches_and_returns_ordered_handles() -> None:
    flow = Flow("fanout")
    question = flow.input(Question)
    handles = flow.fanout(question, draft_answer, check_answer)
    assert isinstance(handles, tuple)
    assert all(isinstance(handle, NodeHandle) for handle in handles)
    assert [handle.name for handle in handles] == ["draft_answer", "check_answer"]
    draft, check = handles
    out = flow.node(
        compose,
        inputs={"draft": draft, "check": check},
        name="compose",
    )
    flow.output(out)
    assert [group.name for group in flow.groups] == [
        "draft_answer",
        "check_answer",
        "compose",
    ]

    result = flow.run(Question(text="hi"))
    answer = result.latest(Answer)
    assert answer is not None
    assert answer.data.text == "HI|ok:hi"
    assert result.latest(Draft).data.text == "HI"  # type: ignore[union-attr]
    assert result.latest(Check).data.tag == "ok:hi"  # type: ignore[union-attr]


def test_flow_fanout_premounted_branch_keeps_extra_inputs() -> None:
    flow = Flow("fanout-extra")
    question = flow.input(Question)
    policy = flow.input(Policy)

    def check_with_policy(item: Question, rules: Policy) -> Check:
        return Check(tag=f"{rules.tag}:{item.text}")

    check_node = flow.node(
        check_with_policy,
        inputs={"rules": policy.readonly()},
        name="policy-check",
    )
    draft, check = flow.fanout(question, draft_answer, check_node)
    out = flow.node(compose, inputs={"draft": draft, "check": check}, name="compose")
    flow.output(out)

    context = Context()
    context.create(Question(text="go"), id="question:1")
    context.create(Policy(tag="strict"), id="policy:1")
    app = flow.compile(validate=False)
    asyncio.run(app.runtime(context).arun())
    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "GO|strict:go"


def test_flow_fanout_supports_any_of_source_and_stage_fanout() -> None:
    flow = Flow("fanout-anyof")
    alpha = flow.input(Alpha)
    beta = flow.input(Beta)

    def first(item: Alpha | Beta) -> First:
        return First(text=item.text)

    def second(item: Alpha | Beta) -> Second:
        return Second(text=item.text.upper())

    branches = flow.fanout(flow.any_of(alpha, beta), first, second)
    assert [handle.name for handle in branches] == ["first", "second"]
    flow.output(branches[0]).output(branches[1])

    context = Context()
    context.create(Alpha(text="a"), id="alpha:1")
    app = flow.compile(validate=False)
    asyncio.run(app.runtime(context).arun())
    assert context.latest(First).data.text == "a"  # type: ignore[union-attr]
    assert context.latest(Second).data.text == "A"  # type: ignore[union-attr]

    staged = Flow("stage-fanout")
    question = staged.input(Question)
    with staged.stage("split") as stage:
        assert isinstance(stage, FlowStage)
        draft, check = stage.fanout(question, draft_answer, check_answer)
        assert stage.nodes == ("draft_answer", "check_answer")
    staged.output(draft).output(check)
    assert [s.name for s in staged.stages] == ["split"]


def test_flow_fanout_errors_are_atomic() -> None:
    flow = Flow("errors")
    question = flow.input(Question)
    base = flow.node(draft_answer, inputs={"question": question}, name="base")
    with pytest.raises(ValueError, match="at least one step"):
        flow.fanout(question)
    with pytest.raises(TypeError, match="source must be a port or NodeHandle"):
        flow.fanout(object(), draft_answer)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="steps must be callables or NodeHandles"):
        flow.fanout(question, 7)  # type: ignore[arg-type]

    def ambiguous(left: Draft, right: Draft) -> Check:
        return Check(tag=left.text + right.text)

    def needs_answer(answer: Answer) -> Check:
        return Check(tag=answer.text)

    with pytest.raises(TypeError, match="matching unbound parameters: left, right"):
        flow.fanout(base, ambiguous)
    assert [group.name for group in flow.groups] == ["base"]
    with pytest.raises(TypeError, match="matching unbound parameters: none"):
        flow.fanout(question, needs_answer)
    assert [group.name for group in flow.groups] == ["base"]

    def already_bound(draft: Draft) -> Check:
        return Check(tag=draft.text)

    bound = flow.node(already_bound, inputs={"draft": base}, name="bound")
    with pytest.raises(TypeError, match="matching unbound parameters: none"):
        flow.fanout(base, bound)
    assert [group.name for group in flow.groups] == ["base", "bound"]


def test_flow_fanout_rejects_foreign_handles_and_stage_level_flow_calls() -> None:
    flow = Flow("one")
    question = flow.input(Question)
    other = Flow("other")
    other_question = other.input(Question)

    with pytest.raises(TypeError, match="belongs to another flow"):
        flow.fanout(other_question, draft_answer)
    other_node = other.node(
        draft_answer, inputs={"question": other_question}, name="draft"
    )
    with pytest.raises(TypeError, match="belongs to another flow"):
        flow.fanout(question, other_node)

    staged = Flow("staged")
    staged_question = staged.input(Question)
    with staged.stage("one") as stage:
        stage.node(draft_answer, inputs={"question": staged_question}, name="draft")
    with pytest.raises(ValueError, match="declares stages"):
        staged.fanout(staged_question, check_answer)
