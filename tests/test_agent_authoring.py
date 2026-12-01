"""`Binding`/structured `Pipeline`/`Application` authoring layer."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Application,
    Binding,
    Chat,
    Consume,
    Context,
    Pipeline,
    RetryPolicy,
    Step,
)
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Answerer(Step[Answer]):
    reads = (Consume(Question),)

    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text.upper())


def test_agent_with_steps_becomes_one_binding():
    retry = RetryPolicy(max_attempts=2)
    agent = Binding(
        Binding(
            "main",
            steps=[Answerer()],
            retry=retry,
            priority=3,
            concurrency_limit=2,
            capabilities=("llm",),
        ),
        consumes=[Consume(Question)],
    )

    assert agent.bindings() == [agent]
    assert agent.name == "main"
    assert agent.consumes[0].artifact_type is Question
    assert agent.retry is retry
    assert agent.priority == 3
    assert agent.concurrency_limit == 2
    assert agent.capabilities == ("llm",)


def test_agent_rejects_empty_steps():
    with pytest.raises(ValueError, match="at least one step"):
        Binding("bad", steps=[])


class _Source:
    """A minimal binding source: the interface Pipeline/Runtime expand."""

    def bindings(self) -> list[Binding]:
        return [Binding("qa:main", steps=[Answerer()])]


def test_pipeline_expands_agents_and_agent_sources():
    pipeline = Pipeline(
        name="qa",
        seed_type=Question,
        answer_type=Answer,
    )
    pipeline.mount([Binding("main", steps=[Answerer()]), _Source()])

    assert pipeline.name == "qa"
    assert pipeline.steps is None
    assert [agent.name for agent in pipeline.agents] == ["main", "qa:main"]
    assert "flowchart LR" in pipeline.mermaid()
    assert pipeline.validate().ok


def test_agent_source_expands_in_runtime():
    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[_Source()]).arun())

    assert context.latest(Answer).data.text == "HELLO"


def test_pipeline_rejects_objects_without_bindings():
    with pytest.raises(TypeError, match=r"\.bindings\(\)"):
        Pipeline().add([object()])


def test_pipeline_requires_a_structure():
    with pytest.raises(ValueError, match="has no bindings"):
        Application(Pipeline())


def test_application_runs_a_structured_pipeline():
    pipeline = Pipeline(
        name="qa",
        seed_type=Question,
        answer_type=Answer,
    )
    pipeline.mount(Binding("main", steps=[Answerer()]))
    runner = Application(pipeline)

    result = runner.run(Question(text="hello"))

    assert result.context.latest(Answer).data.text == "HELLO"
    assert runner.last_result is result
    assert runner.answer(Question(text="bye")).text == "BYE"
    assert runner.describe().seed_schema is not None


def test_application_does_not_change_pipeline_running():
    group = Binding("group", steps=[Answerer()])
    pipeline = Pipeline(seed_type=Question, answer_type=Answer).add([group])
    runner = Application(pipeline)

    assert runner.run(Question(text="x")).context.latest(Answer).data.text == "X"
    assert (
        Application(pipeline).run(Question(text="y")).context.latest(Answer).data.text
        == "Y"
    )


def test_runtime_accepts_agents():
    agent = Binding("main", steps=[Answerer()])
    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[agent]).arun())

    assert context.latest(Answer).data.text == "HELLO"


def test_chat_accepts_a_pipeline_without_answer_type():
    pipeline = Pipeline(seed_type=Question)
    pipeline.mount(Binding("main", steps=[Answerer()]))
    chat = Chat(pipeline=pipeline)

    assert asyncio.run(chat.invoke("hello", session_id="s1"))["reply"] == "HELLO"
    assert chat.agents is not None
    assert chat.agents[0].name == "main"
    assert chat.agents == chat.agents


def test_tool_agent_constructor_takes_keywords():
    from reactifact.llm_agent import HITLLMAgent

    agent = Binding(
        HITLLMAgent(
            name="qa",
            system="answer briefly",
            tools=[],
            steps=[Answerer()],
            max_steps=3,
            max_asks=1,
            temperature=0.2,
            resume_announce=lambda answer: f"Accepted: {answer}",
        ),
        consumes=[Consume(Question)],
    )

    assert isinstance(agent, Binding)
    assert agent.name == "qa"
    assert agent.system == "answer briefly"
    assert agent.max_steps == 3
    assert agent.max_asks == 1
    assert agent.temperature == 0.2
    assert agent.steps is not None and len(agent.steps) == 2  # tool loop + answerer
    assert agent.resume_announce is not None


def test_chat_accepts_a_pipeline():
    pipeline = Pipeline(
        name="qa",
        seed_type=Question,
        answer_type=Answer,
    )
    pipeline.mount(Binding("main", steps=[Answerer()]))
    chat = Chat(pipeline=pipeline)

    reply = asyncio.run(chat.invoke("hello", session_id="s1"))

    assert reply["reply"] == "HELLO"
    assert asyncio.run(chat.answer("typed", session_id="s2")).text == "TYPED"
