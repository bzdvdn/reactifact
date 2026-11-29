"""`Agent` and the `@agent` decorator: the small and big authoring forms."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Agent,
    Binding,
    Consume,
    Context,
    EventType,
    Read,
    Step,
    step,
)
from reactifact.agent import agent
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Upper(BaseModel):
    text: str


class Lower(BaseModel):
    text: str


class UpperStep(Step):
    reads = (Question,)
    produces = (Upper,)

    async def run(self, question: Question) -> Upper:
        return Upper(text=question.text.upper())


class LowerStep(Step):
    reads = (Question,)
    produces = (Lower,)

    async def run(self, question: Question) -> Lower:
        return Lower(text=question.text.lower())


def test_agent_derives_its_trigger_set_from_steps():
    agent = Agent("derived", steps=[UpperStep()])

    assert [trigger.artifact_type for trigger in agent.triggers] == [
        Question,
        Question,
    ]

    binding = Binding(Agent("derived-class", steps=[UpperStep()]))
    assert binding.consumes == []
    assert [trigger.artifact_type for trigger in binding.triggers] == [
        Question,
        Question,
    ]


def test_dev_mode_warning_is_silent_with_explicit_consumes(monkeypatch):
    monkeypatch.setenv("REACTIFACT_DEV", "1")
    import warnings as warnings_module

    with warnings_module.catch_warnings():
        warnings_module.simplefilter("error")
        Binding(Agent("explicit", steps=[UpperStep()]), consumes=[Consume(Question)])


def test_dev_mode_warning_is_opt_in(monkeypatch):
    monkeypatch.delenv("REACTIFACT_DEV", raising=False)
    monkeypatch.delenv("REACTIFACT_ENV", raising=False)
    import warnings as warnings_module

    with warnings_module.catch_warnings():
        warnings_module.simplefilter("error")
        Agent("derived", steps=[UpperStep()])


def test_step_reads_are_the_input_contract():
    @step(produces=Upper, reads=Question)
    def upper(question: Question) -> Upper:
        return Upper(text=question.text.upper())

    assert upper.reads is not None
    assert upper.reads[0].artifact_type is Question
    assert upper.inputs[0].artifact_type is Question
    assert upper.wake_specs()[0].artifact_type is Question
    assert upper.reads[0].artifact_type is Question


def test_read_specs_is_a_deprecated_alias():
    with pytest.warns(DeprecationWarning, match="wake_specs"):
        specs = UpperStep().read_specs()
    assert specs is not None
    assert specs[0].artifact_type is Question


def test_typed_parameters_are_automatic_reads():
    @step
    def upper(question: Question) -> Upper:
        return Upper(text=question.text.upper())

    assert upper.reads is not None
    assert upper.reads[0].artifact_type is Question


def test_authoring_package_layout():
    import importlib

    agent_pkg = importlib.import_module("reactifact.agent")
    step_pkg = importlib.import_module("reactifact.agent.step")

    assert agent_pkg.Agent is Agent
    assert step_pkg.Step is Step


def test_read_and_consume_share_selector_behavior():
    from reactifact.selector import Selector

    read = Read.by_field(Question, "text", "hello")
    consume = Consume.on_create(Question)

    assert isinstance(read, Selector)
    assert isinstance(consume, Selector)
    assert read.artifact_type is Question
    assert consume.event_types == [EventType.ARTIFACT_CREATED]
    assert read.to_consume().wakes is True
    assert not hasattr(Read, "wakes")
    assert not hasattr(Read, "required")
    assert not hasattr(Read, "on_delete")


def test_read_after_delete_is_event_only():
    read = Read.after_delete(Question)

    assert read.event_types == [EventType.ARTIFACT_DELETED]
    assert read.collect(Context()) == []


def test_big_agent_runs_its_steps_together():
    agent = Binding(
        Agent(
            "shout",
            steps=[UpperStep(), LowerStep()],
        ),
        consumes=[Question],
    )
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

    phase = Binding(QAAgent("!"), consumes=[Consume(Question)])

    assert phase.steps is not None
    assert len(phase.steps) == 1
    assert phase.agent.upper._owner is phase.agent

    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[phase]).arun())

    assert context.latest(Upper).data.text == "HELLO!"


def test_agent_decorator_builds_one_step_agent():
    @agent
    async def upper(question: Question) -> Upper:
        return Upper(text=question.text.upper())

    assert isinstance(upper, Agent)
    assert upper.name == "upper"

    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[upper]).arun())

    assert context.latest(Upper).data.text == "HELLO"


def test_agent_decorator_accepts_policy_and_rejects_consumes():
    @agent(name="lower", priority=5)
    async def lower(question: Question) -> Lower:
        return Lower(text=question.text.lower())

    assert lower.name == "lower"
    assert lower.priority == 5

    bound = Binding(lower, consumes=[Consume(Question)])
    assert bound.consumes[0].artifact_type is Question

    with pytest.raises(TypeError, match="consumes"):

        @agent(consumes=[Consume(Question)])
        async def invalid(question: Question) -> Lower:
            return Lower(text=question.text.lower())


def test_agent_decorator_without_inputs_is_a_pure_agent():
    @agent
    async def blind() -> Upper:
        return Upper(text="no input")

    assert isinstance(blind, Agent)
    assert isinstance(blind, Binding) is False
    assert blind.triggers == []
