"""`Join`: an AND across artifact types for `Step.on`."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Context
from reactifact._group import Group
from reactifact._step import Join, Select, Step, StepInvocation
from reactifact.contracts import describe_contracts
from reactifact.runtime import Runtime
from reactifact.validate import validate_contracts


class Report(BaseModel):
    thread_id: str
    kind: str = "report"
    text: str


class Question(BaseModel):
    thread_id: str
    kind: str = "question"
    text: str


class Reply(BaseModel):
    text: str


def _join() -> Join:
    return Join(
        Select[Report].by_field("kind", "report"),
        Select[Question].by_field("kind", "question"),
        key=lambda data: data.thread_id,
    )


def _group(step: Step, name: str = "join") -> Group:
    return Group(steps=[step], on=_join(), name=name)


class JoinStep(Step):
    produces = (Reply,)

    async def run(self, report: Report, question: Question) -> Reply:
        return Reply(text=f"{report.text}:{question.text}")


class InspectInputs(Step):
    produces = (Reply,)

    async def run(self, call: StepInvocation) -> Reply:
        names = sorted(type(artifact.data).__name__ for artifact in call.inputs)
        return Reply(text=",".join(names))


def test_join_waits_for_both_types_of_the_same_key():
    context = Context()
    context.create(Report(thread_id="t1", text="r1"))
    runtime = Runtime(context, groups=[_group(JoinStep())])
    asyncio.run(runtime.arun())
    assert context.list_artifacts(Reply) == []

    context.create(Question(thread_id="t2", text="q2"))
    asyncio.run(runtime.arun())
    assert context.list_artifacts(Reply) == []

    context.create(Question(thread_id="t1", text="q1"))
    asyncio.run(runtime.arun())
    assert [artifact.data.text for artifact in context.list_artifacts(Reply)] == [
        "r1:q1"
    ]


def test_join_resolves_parameters_from_the_trigger_group():
    context = Context()
    context.create(Report(thread_id="t1", text="r1"))
    context.create(Report(thread_id="t2", text="r2"))
    context.create(Question(thread_id="t1", text="q1"))

    asyncio.run(Runtime(context, groups=[_group(JoinStep())]).arun())

    assert {artifact.data.text for artifact in context.list_artifacts(Reply)} == {
        "r1:q1"
    }


def test_join_filters_the_step_inputs_to_the_trigger_group():
    context = Context()
    context.create(Report(thread_id="t1", text="r1"))
    context.create(Report(thread_id="t2", text="r2"))
    context.create(Question(thread_id="t1", text="q1"))

    asyncio.run(Runtime(context, groups=[_group(InspectInputs())]).arun())

    assert {artifact.data.text for artifact in context.list_artifacts(Reply)} == {
        "Question,Report"
    }


def test_join_applies_part_conditions():
    context = Context()
    context.create(Report(thread_id="t1", kind="note", text="r1"))
    context.create(Question(thread_id="t1", kind="question", text="q1"))

    asyncio.run(Runtime(context, groups=[_group(JoinStep())]).arun())

    assert context.list_artifacts(Reply) == []


def test_join_requires_an_explicit_type_for_select_parts():
    with pytest.raises(TypeError, match="explicit artifact type"):
        Join(
            Select.by_field("kind", "report"),
            Select[Question].by_field("kind", "question"),
            key=lambda data: data.thread_id,
        )


def test_join_requires_at_least_two_parts():
    with pytest.raises(ValueError, match="at least two"):
        Join(Report, key=lambda data: data.thread_id)


def test_join_rejects_duplicate_parts():
    with pytest.raises(ValueError, match="duplicate part"):
        Join(Report, Report, key=lambda data: data.thread_id)


def test_join_rejects_part_specific_event_types():
    with pytest.raises(TypeError, match="agree on event_types"):
        Join(
            Select[Report].on_create(),
            Select[Question].on_update(),
            key=lambda data: data.thread_id,
        )


def test_join_appears_in_static_contracts():
    report = describe_contracts([_group(JoinStep())])
    consumes = report.agents[0].consumes
    assert [consume.artifact for consume in consumes] == ["Report & Question"]


def test_join_step_is_reachable_without_explicit_consumes():
    report = validate_contracts(
        groups=[_group(JoinStep())],
        seeds=[Report, Question],
    )
    assert not any(issue.code == "step_unreachable" for issue in report.issues)


class BareTypeStep(Step):
    produces = (Reply,)

    async def run(self, report: Report) -> Reply:
        return Reply(text=report.text)


class TypedSelectStep(Step):
    produces = (Reply,)

    async def run(self, report: Report) -> Reply:
        return Reply(text=report.text)


def test_on_accepts_a_bare_type():
    context = Context()
    context.create(Report(thread_id="t1", text="r1"))

    asyncio.run(
        Runtime(
            context, groups=[Group(steps=[BareTypeStep()], on=Report, name="bare")]
        ).arun()
    )

    assert [artifact.data.text for artifact in context.list_artifacts(Reply)] == ["r1"]


def test_on_accepts_a_bare_typed_select():
    context = Context()
    context.create(Report(thread_id="t1", text="r1"))

    asyncio.run(
        Runtime(
            context,
            groups=[Group(steps=[TypedSelectStep()], on=Select[Report], name="typed")],
        ).arun()
    )

    assert [artifact.data.text for artifact in context.list_artifacts(Reply)] == ["r1"]


def test_join_accepts_bare_typed_selects():
    consume = Join(Select[Report], Select[Question], key=lambda data: data.thread_id)
    assert consume.require == (Report, Question)
