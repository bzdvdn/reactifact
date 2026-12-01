"""`@step(provenance=...)` — edges from what the step actually read."""

from __future__ import annotations

import asyncio
from typing import Annotated

from pydantic import BaseModel
from reactifact import (
    SUPPORTED_BY,
    Artifact,
    Binding,
    Budget,
    Consume,
    Context,
    Effects,
    Select,
    step,
)
from reactifact.runtime import Runtime


class Input(BaseModel):
    value: int


class Output(BaseModel):
    value: int


@step(produces=Output, reads=Input, provenance=True)
def auto(input: Input) -> Output:
    return Output(value=input.value + 1)


@step(produces=Output, reads=Input)
def manual(input: Input) -> Output:
    return Output(value=input.value + 1)


@step(produces=Output, reads=Input, provenance=SUPPORTED_BY)
def named_relation(input: Input) -> Output:
    return Output(value=input.value + 1)


@step(produces=Output, reads=Input, provenance=True)
def explicit(input: Artifact[Input], effects: Effects) -> None:
    handle = effects.create(Output(value=input.data.value))
    assert handle is not None
    handle.link("custom", input)
    return None


def run(agents, seed: list[tuple[str, int]]) -> Context:
    context = Context()
    runtime = Runtime(context, agents=agents, budget=Budget(max_runs=10))
    for artifact_id, value in seed:
        context.create(Input(value=value), id=artifact_id)
    asyncio.run(runtime.arun())
    return context


def edges(context: Context, artifact_type: type[BaseModel]) -> list[tuple[str, str]]:
    artifact = context.latest(artifact_type)
    assert artifact is not None
    return [
        (rel.relation, rel.target_id)
        for rel in context.relations(source_id=artifact.id)
    ]


def test_provenance_points_at_the_input_the_step_resolved():
    context = run([Binding("a", steps=[auto])], [("in", 1)])
    assert edges(context, Output) == [("derived_from", "in")]


def test_provenance_off_by_default():
    context = run([Binding("a", steps=[manual])], [("in", 1)])
    assert edges(context, Output) == []


def test_provenance_accepts_a_relation_constant():
    context = run([Binding("a", steps=[named_relation])], [("in", 1)])
    assert edges(context, Output) == [("supported_by", "in")]


def test_provenance_uses_the_latest_match_not_every_input():
    context = run(
        [Binding("a", steps=[auto])],
        [("old", 1), ("new", 2)],
    )
    assert edges(context, Output) == [("derived_from", "new")]


def test_explicit_link_wins_over_provenance():
    context = run([Binding("a", steps=[explicit])], [("in", 1)])
    assert edges(context, Output) == [("custom", "in")]


class Trigger(BaseModel):
    value: int


class Signal(BaseModel):
    value: int = 0


class ContextDoc(BaseModel):
    text: str


class LeftDoc(BaseModel):
    text: str


class RightDoc(BaseModel):
    text: str


class Answer(BaseModel):
    value: int


@step(provenance=True)
def from_trigger(
    trigger: Trigger,
    doc: Annotated[ContextDoc, Select.data_only()],
) -> Answer:
    return Answer(value=trigger.value)


@step(provenance=True)
def compose_read_only(
    left: Annotated[LeftDoc, Select.data_only()],
    right: Annotated[RightDoc, Select.data_only()],
) -> Answer:
    return Answer(value=len(left.text) + len(right.text))


def test_provenance_skips_data_only_inputs_when_the_step_has_a_gate():
    context = Context()
    context.create(Trigger(value=1), id="trigger")
    context.create(ContextDoc(text="context"), id="doc")

    asyncio.run(Runtime(context, agents=[Binding("a", steps=[from_trigger])]).arun())

    assert edges(context, Answer) == [("derived_from", "trigger")]


def test_provenance_links_every_input_when_the_step_is_all_read_only():
    context = Context()
    context.create(LeftDoc(text="left"), id="left")
    context.create(RightDoc(text="right"), id="right")
    context.create(Signal(), id="signal")
    binding = Binding(
        steps=[compose_read_only],
        consumes=[Consume(Signal)],
        name="compose",
    )

    asyncio.run(Runtime(context, bindings=[binding]).arun())

    assert edges(context, Answer) == [
        ("derived_from", "left"),
        ("derived_from", "right"),
    ]
