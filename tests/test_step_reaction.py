"""`StepReaction`/`Group.step`: per-step wake contracts inside one group."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Application, Context
from reactifact._group import Group, StepReaction
from reactifact._pipeline import Pipeline
from reactifact._step import Select, Step, step
from reactifact.contracts import describe_contracts
from reactifact.runtime import Runtime


class Kind(BaseModel):
    value: str


class Other(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Note(BaseModel):
    text: str


def _builders(calls: list[str]):
    @step
    def only_a(kind: Kind) -> Answer:
        calls.append("a")
        return Answer(text=kind.value)

    @step
    def only_b(other: Other) -> Note:
        calls.append("b")
        return Note(text=other.text)

    return only_a, only_b


def test_step_reaction_narrows_one_step_inside_a_group():
    calls: list[str] = []
    only_a, only_b = _builders(calls)
    group = Group(
        steps=[
            StepReaction(only_a, on=Select[Kind].by_field("value", "a")),
            StepReaction(only_b, on=Other),
        ],
        on=[Kind, Other],
        name="split",
    )
    context = Context()
    context.create(Kind(value="b"))
    context.create(Other(text="other"))

    asyncio.run(Runtime(context, groups=[group]).arun())

    # The group woke on both types; only the step whose reaction matched ran.
    assert calls == ["b"]

    context.create(Kind(value="a"))
    asyncio.run(Runtime(context, groups=[group]).arun())

    assert calls == ["b", "a"]


def test_reaction_only_group_derives_its_wake_contract_from_the_union():
    calls: list[str] = []
    only_a, only_b = _builders(calls)

    group = Group(
        steps=[StepReaction(only_a, on=Kind), StepReaction(only_b, on=Other)],
        name="split",
    )

    assert group.wake_source == "reaction"
    assert [consume.artifact_type for consume in group.on] == [Kind, Other]
    assert {trigger.artifact_type for trigger in group.triggers} == {Kind, Other}


def test_reaction_only_group_can_be_mounted():
    calls: list[str] = []
    only_a, only_b = _builders(calls)
    pipeline = Pipeline(
        seed_type=Kind,
        answer_type=Answer,
        extra_seed_types=(Other,),
        extra_terminal_types=(Note,),
        name="qa",
    )
    pipeline.mount(
        Group(
            steps=[StepReaction(only_a, on=Kind), StepReaction(only_b, on=Other)],
            name="split",
        )
    )

    result = Application(pipeline).run(Kind(value="hello"))

    assert calls == ["a"]
    assert result.latest(Answer).data.text == "hello"


def test_group_step_builder_wires_one_step_at_a_time():
    calls: list[str] = []
    only_a, only_b = _builders(calls)
    group = Group(name="split")

    assert group.step(only_a, on=Kind) is group
    group.step(StepReaction(only_b, on=Other))

    assert [step.name for step in group.steps] == ["only_a", "only_b"]
    assert [consume.artifact_type for consume in group.on] == [Kind, Other]


def test_group_step_builder_keeps_an_explicit_wake_contract():
    calls: list[str] = []
    only_a, _ = _builders(calls)
    group = Group(name="explicit", on=[Kind])

    group.step(only_a, on=Other)

    assert [consume.artifact_type for consume in group.on] == [Kind]


def test_reaction_typed_parameters_become_reads():
    calls: list[str] = []

    @step
    def combine(kind: Kind) -> Answer:
        calls.append(kind.value)
        return Answer(text=kind.value)

    group = Group(
        steps=[StepReaction(combine, on=Kind)],
        on=[Kind, Other],
        name="combine",
    )

    (built,) = group.steps
    assert [select.artifact_type for select in built.inputs] == [Kind]
    assert [consume.artifact_type for consume in (built.gate_specs() or ())] == [Kind]
    assert built._gate_override is not None

    (spec,) = built.input_specs()
    assert spec.gate is False
    assert spec.read_only is True
    assert spec.gate_source == "reaction"


def test_group_accepts_a_reaction_as_its_unit():
    calls: list[str] = []
    only_a, _ = _builders(calls)

    group = Group(StepReaction(only_a, on=Kind), on=Kind)

    assert group.name == "only_a"
    assert [step.name for step in group.steps] == ["only_a"]


def test_contracts_show_the_per_step_reaction():
    calls: list[str] = []
    only_a, only_b = _builders(calls)
    group = Group(
        steps=[StepReaction(only_a, on=Kind), StepReaction(only_b, on=Other)],
        name="split",
    )

    report = describe_contracts([group])
    steps = {step.name: step for step in report.agents[0].steps}

    assert [consume.artifact for consume in steps["only_a"].consumes] == ["Kind"]
    assert [consume.artifact for consume in steps["only_b"].consumes] == ["Other"]
    assert steps["only_a"].reads[0].gate_source == "reaction"
    assert steps["only_a"].reads[0].read_only is True


def test_step_reaction_requires_a_step_and_a_contract():
    calls: list[str] = []
    only_a, _ = _builders(calls)

    with pytest.raises(TypeError, match="StepReaction.step"):
        StepReaction("only_a", on=Kind)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="StepReaction.on"):
        StepReaction(only_a, on=[])


def test_group_step_rejects_ambiguous_units():
    calls: list[str] = []
    only_a, _ = _builders(calls)

    with pytest.raises(TypeError, match="on= or a StepReaction"):
        Group(name="x").step(StepReaction(only_a, on=Kind), on=Kind)
    with pytest.raises(TypeError, match="Step or a StepReaction"):
        Group(name="x").step("only_a")  # type: ignore[arg-type]


def test_reaction_on_several_types_is_an_or_without_a_presence_gate():
    calls: list[str] = []

    @step
    def react() -> Answer:
        calls.append("run")
        return Answer(text="ok")

    group = Group(
        steps=[StepReaction(react, on=[Kind, Other])],
        name="or",
    )
    context = Context()
    context.create(Kind(value="only-kind"))

    asyncio.run(Runtime(context, groups=[group]).arun())

    # `Other` never exists; an OR reaction must still run on `Kind`.
    assert calls == ["run"]


def test_branch_raw_step_wakes_only_on_the_branch_event():
    class Turn(BaseModel):
        status: str

    class BuildAnswer(Step):
        produces = (Answer,)

        async def run(
            self,
            evidences: list[Note],
            answer: Answer | None,
        ) -> Answer:
            return Answer(text=str(len(evidences)))

    pipeline = Pipeline(seed_type=Turn, answer_type=Answer, name="branch")
    pipeline.branch(
        on=Turn,
        key=lambda data: data.status,
        cases={"answerable": BuildAnswer()},
    )

    (group,) = pipeline.groups
    assert [consume.artifact_type for consume in group.on] == [Turn]
    assert {trigger.artifact_type for trigger in group.triggers} == {Turn}


def test_branch_cases_require_a_group_for_a_reaction():
    calls: list[str] = []
    only_a, _ = _builders(calls)
    pipeline = Pipeline(seed_type=Kind, answer_type=Answer, name="qa")

    with pytest.raises(TypeError, match="wrap a StepReaction in Group"):
        pipeline.branch(
            on=Kind,
            key=lambda kind: kind.value,
            cases={"a": [StepReaction(only_a, on=Kind)]},
        )


def test_step_reaction_does_not_mutate_the_original_step():
    calls: list[str] = []
    only_a, _ = _builders(calls)

    reaction = StepReaction(only_a, on=Kind)
    built = reaction.build()

    assert built is not only_a
    assert only_a._gate_override is None
    assert built._gate_override is not None
    assert [consume.artifact_type for consume in built.gate_specs() or ()] == [Kind]
