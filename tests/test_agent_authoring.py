"""`Agent`/structured `Pipeline`/`Application` authoring layer."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Agent,
    Application,
    Chat,
    Consume,
    Context,
    Group,
    Pipeline,
    RetryPolicy,
    RunConfig,
    Select,
    Step,
)
from reactifact.runtime import Runtime


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Answerer(Step):
    produces = (Answer,)
    reads = (Consume(Question),)

    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text.upper())


def test_agent_with_steps_becomes_one_agent():
    retry = RetryPolicy(max_attempts=2)
    agent = Agent(
        Agent(
            "main",
            steps=[Answerer()],
            retry=retry,
            priority=3,
            concurrency_limit=2,
            capabilities=("llm",),
        ),
        consumes=[Consume(Question)],
    )

    assert agent.as_units() == [agent]
    assert agent.agents() == [agent]  # compatibility alias
    assert agent.name == "main"
    assert agent.consumes[0].artifact_type is Question
    assert agent.retry is retry
    assert agent.priority == 3
    assert agent.concurrency_limit == 2
    assert agent.capabilities == ("llm",)


def test_agent_rejects_empty_steps():
    with pytest.raises(ValueError, match="at least one step"):
        Agent("bad", steps=[])


class _Source:
    """A minimal agent source: the interface Pipeline/Runtime expand."""

    def agents(self) -> list[Agent]:
        return [Agent("qa:main", steps=[Answerer()], consumes=[Consume(Question)])]


def test_pipeline_expands_agents_and_agent_sources():
    pipeline = Pipeline(
        name="qa",
        seed_type=Question,
        answer_type=Answer,
    )
    pipeline.mount(
        [
            Agent("main", steps=[Answerer()], consumes=[Consume(Question)]),
            _Source(),
        ]
    )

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


def test_pipeline_mount_requires_consumes_for_a_prebuilt_agent():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)

    with pytest.raises(TypeError, match="has no consumes"):
        pipeline.mount(Agent("main", steps=[Answerer()]))

    pipeline.mount(Agent("main", steps=[Answerer()]), consumes=Question)
    assert [agent.name for agent in pipeline.agents] == ["main"]


def test_pipeline_mount_still_accepts_a_raw_step():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount(Answerer())

    assert [agent.name for agent in pipeline.agents] == ["Answerer"]


def test_pipeline_rejects_objects_without_agents():
    with pytest.raises(TypeError, match=r"\.agents\(\)"):
        Pipeline().add([object()])


def test_pipeline_requires_a_structure():
    with pytest.raises(ValueError, match="has no agents"):
        Application(Pipeline())


def test_application_runs_a_structured_pipeline():
    pipeline = Pipeline(
        name="qa",
        seed_type=Question,
        answer_type=Answer,
    )
    pipeline.mount(Agent("main", steps=[Answerer()], consumes=[Consume(Question)]))
    runner = Application(pipeline)

    result = runner.run(Question(text="hello"))

    assert result.context.latest(Answer).data.text == "HELLO"
    assert runner.last_result is result
    assert runner.answer(Question(text="bye")).text == "BYE"
    assert runner.describe().seed_schema is not None


def test_application_does_not_change_pipeline_running():
    group = Agent("group", steps=[Answerer()], consumes=[Consume(Question)])
    pipeline = Pipeline(seed_type=Question, answer_type=Answer).add([group])
    runner = Application(pipeline)

    assert runner.run(Question(text="x")).context.latest(Answer).data.text == "X"
    assert (
        Application(pipeline).run(Question(text="y")).context.latest(Answer).data.text
        == "Y"
    )


def test_runtime_accepts_agents():
    agent = Agent("main", steps=[Answerer()])
    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, agents=[agent]).arun())

    assert context.latest(Answer).data.text == "HELLO"


def test_group_is_the_canonical_name_for_agent():
    from reactifact import Group
    from reactifact.group import (
        Group as GroupFromPackage,
    )
    from reactifact.group import (
        HITLToolGroup,
        ToolUseGroup,
    )

    assert Agent is Group is GroupFromPackage
    assert ToolUseGroup.__name__ == "ToolUseGroup"
    assert HITLToolGroup.__name__ == "HITLToolGroup"


def test_pipeline_group_is_the_canonical_wiring_call():
    from reactifact import Group

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    group = pipeline.group(Answerer(), consumes=[Consume(Question)], name="answer")

    assert isinstance(group, Group)
    assert pipeline.groups == [group]
    assert pipeline.agents == pipeline.groups


def test_runtime_accepts_groups_and_rejects_groups_with_agents():
    group = Agent("main", steps=[Answerer()])
    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, groups=[group]).arun())
    assert context.latest(Answer).data.text == "HELLO"

    with pytest.raises(TypeError, match="groups= or agents="):
        Runtime(Context(), groups=[group], agents=[group])


def test_group_is_the_canonical_name_and_agent_is_an_alias():
    from reactifact.agent import Agent as LegacyAgent
    from reactifact.group import Group as CanonicalGroup

    assert Group is Agent
    assert LegacyAgent is Group
    assert CanonicalGroup is Group


def test_on_is_the_canonical_wake_contract():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    via_group = pipeline.group(Answerer(), on=Question, name="group")
    via_step = pipeline.step(Answerer(), on=Consume(Question), name="step")
    via_mount = pipeline.mount(Answerer(), on=Question)[0]
    standalone = Group(steps=[Answerer()], on=Question, name="standalone")

    for group in (via_group, via_step, via_mount, standalone):
        assert group.consumes[0].artifact_type is Question
    assert pipeline.groups == [via_group, via_step, via_mount]


def test_on_accepts_a_typed_select_filter():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    group = pipeline.step(Answerer(), on=Select[Question].by_status("ready"))

    assert group.consumes[0].artifact_type is Question


def test_mount_accepts_on_too():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    mounted = pipeline.mount(Answerer(), on=Question)

    assert mounted[0].consumes[0].artifact_type is Question


def test_on_and_consumes_are_mutually_exclusive():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)

    with pytest.raises(TypeError, match="consumes= or on="):
        pipeline.group(Answerer(), on=Question, consumes=[Consume(Question)])


def test_pipeline_group_is_canonical_and_agent_is_an_alias():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    group = pipeline.group(Answerer(), consumes=[Consume(Question)], name="answer")
    legacy = pipeline.agent(Answerer(), consumes=[Consume(Question)], name="legacy")

    assert isinstance(group, Group)
    assert isinstance(legacy, Group)
    assert pipeline.groups == pipeline.agents == [group, legacy]


def test_runtime_accepts_groups_and_rejects_mixing_aliases():
    group = Group("main", steps=[Answerer()])
    context = Context()
    context.create(Question(text="hello"))

    asyncio.run(Runtime(context, groups=[group]).arun())

    assert context.latest(Answer).data.text == "HELLO"
    with pytest.raises(TypeError, match="groups= or agents="):
        Runtime(Context(), groups=[group], agents=[group])


def test_pipeline_to_application_is_the_canonical_boundary():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.step(Answerer(), on=Question)

    app = pipeline.to_application(config=RunConfig(budget=None))

    assert isinstance(app, Application)
    assert app.pipeline is pipeline
    assert app.run(Question(text="hi")).latest(Answer).data.text == "HI"


def test_chat_accepts_a_pipeline_without_answer_type():
    pipeline = Pipeline(seed_type=Question)
    pipeline.mount(Agent("main", steps=[Answerer()], consumes=[Consume(Question)]))
    chat = Chat(pipeline=pipeline)

    assert asyncio.run(chat.invoke("hello", session_id="s1"))["reply"] == "HELLO"
    assert chat.agents is not None
    assert chat.agents[0].name == "main"
    assert chat.agents == chat.agents


def test_tool_agent_constructor_takes_keywords():
    from reactifact.agent import HITLToolAgent

    agent = Agent(
        HITLToolAgent(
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

    assert isinstance(agent, Agent)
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
    pipeline.mount(Agent("main", steps=[Answerer()], consumes=[Consume(Question)]))
    chat = Chat(pipeline=pipeline)

    reply = asyncio.run(chat.invoke("hello", session_id="s1"))

    assert reply["reply"] == "HELLO"
    assert asyncio.run(chat.answer("typed", session_id="s2")).text == "TYPED"
