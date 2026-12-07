"""`Agent` is the single group: steps, policy and the wake contract."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util

import pytest
from pydantic import BaseModel
from reactifact import Agent, Consume, Context, EventType, Select, Step, step
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Upper(BaseModel):
    text: str


class Lower(BaseModel):
    text: str


class UpperStep(Step):
    select = (Question,)
    produces = (Upper,)

    async def run(self, question: Question) -> Upper:
        return Upper(text=question.text.upper())


class LowerStep(Step):
    select = (Question,)
    produces = (Lower,)

    async def run(self, question: Question) -> Lower:
        return Lower(text=question.text.lower())


def test_group_produces_is_the_union_in_declaration_order():
    class BothStep(Step):
        produces = (Upper, Lower)

        async def run(self) -> tuple[Upper, Lower]:
            return Upper(text="u"), Lower(text="l")

    group = Agent(steps=[BothStep(), UpperStep(), LowerStep()])

    assert group.produces == (Upper, Lower)
    assert Agent().produces == ()


def test_agent_module_is_the_canonical_package():
    assert importlib.util.find_spec("reactifact.binding") is None
    assert importlib.util.find_spec("reactifact.agent") is not None


def test_unbound_agent_derives_its_trigger_set_from_steps():
    agent = Agent("derived", steps=[UpperStep()])

    assert [trigger.artifact_type for trigger in agent.triggers] == [
        Question,
        Question,
    ]
    assert agent.consumes == []


def test_agent_unit_clones_and_overrides_consumes():
    base = Agent("derived-class", steps=[UpperStep()])
    bound = Agent(base, on=[Consume(Question)])

    assert bound.name == "derived-class"
    assert [spec.artifact_type for spec in bound.consumes] == [Question]
    assert [trigger.artifact_type for trigger in bound.triggers] == [
        Question,
        Question,
    ]
    assert bound.steps == base.steps


def test_agent_accepts_a_single_step_unit():
    agent = Agent(UpperStep())

    assert agent.name == "UpperStep"
    assert agent.steps == [agent.steps[0]]
    assert agent.triggers


def test_step_select_declaration():
    @step(produces=Upper, select=Question)
    def upper(question: Question) -> Upper:
        return Upper(text=question.text.upper())

    assert upper.selects is not None
    assert upper.selects[0].artifact_type is Question
    assert upper.inputs[0].artifact_type is Question
    assert upper.wake_specs()[0].artifact_type is Question


def test_read_specs_is_a_deprecated_alias():
    with pytest.warns(DeprecationWarning, match="wake_specs"):
        specs = UpperStep().read_specs()
    assert specs is not None
    assert specs[0].artifact_type is Question


def test_typed_parameters_are_automatic_reads():
    @step
    def upper(question: Question) -> Upper:
        return Upper(text=question.text.upper())

    assert upper.selects is not None
    assert upper.selects[0].artifact_type is Question


def test_authoring_package_layout():
    agent_pkg = importlib.import_module("reactifact.agent")
    step_pkg = importlib.import_module("reactifact.step")

    assert agent_pkg.Agent is Agent
    assert step_pkg.Step is Step
    assert step_pkg.step is step


def test_read_and_consume_share_selector_behavior():
    from reactifact.selector import Selector

    read = Select.by_field(Question, "text", "hello")
    consume = Consume.on_create(Question)

    assert isinstance(read, Selector)
    assert isinstance(consume, Selector)
    assert read.artifact_type is Question
    assert consume.event_types == [EventType.ARTIFACT_CREATED]
    assert read.to_consume().wakes is True
    assert not hasattr(Select, "wakes")
    assert not hasattr(Select, "on_delete")


def test_read_after_delete_is_event_only():
    read = Select.after_delete(Question)

    assert list(read.event_types) == [EventType.ARTIFACT_DELETED]
    assert read.collect(Context()) == []


def test_agent_runs_its_steps_together():
    agent = Agent(Agent("shout", steps=[UpperStep(), LowerStep()]), on=[Question])
    context = Context()
    context.create(Question(text="Hello"))

    asyncio.run(Runtime(context, agents=[agent]).arun())

    assert context.latest(Upper).data.text == "HELLO"
    assert context.latest(Lower).data.text == "hello"


def test_agent_subclass_can_declare_steps_as_methods():
    class QAAgent(Agent):
        name = "qa"

        def __init__(self, suffix: str):
            self.suffix = suffix
            super().__init__()

        @step(produces=Upper)
        async def upper(self, question: Question) -> Upper:
            return Upper(text=question.text.upper() + self.suffix)

    phase = Agent(QAAgent("!"), on=[Consume(Question)])

    assert phase.steps is not None
    assert len(phase.steps) == 1
    assert phase.upper._owner is phase

    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[phase]).arun())

    assert context.latest(Upper).data.text == "HELLO!"
