"""`Pipeline` wiring: agents and their artifact-driven wake sets."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Agent, Application, Consume, Pipeline, Step
from reactifact.pipeline import PipelineFragment


class Query(BaseModel):
    text: str


class Classified(BaseModel):
    kind: str


class Answer(BaseModel):
    text: str


class Classify(Step):
    produces = (Classified,)
    select = (Query,)

    async def run(self, query: Query) -> Classified:
        return Classified(kind="billing" if "invoice" in query.text else "general")


class AnswerFor(Step):
    produces = (Answer,)
    select = (Classified,)

    async def run(self, classified: Classified) -> Answer:
        return Answer(text=classified.kind)


def test_flow_wires_and_builds_a_pipeline():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="qa")
    classify = flow.on(Query, Agent("classify", steps=[Classify()]))
    flow.on(Classified, Agent("answer", steps=[AnswerFor()]))

    app = Application(flow)

    assert app.agents == [classify, app.agents[1]]
    assert app.agents == [classify, app.agents[1]]
    assert app.pipeline is not None
    result = app.run(Query(text="invoice 42"))
    assert result.latest(Answer).data.text == "billing"


def test_flow_branch_is_a_reaction_condition():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="branched")
    classify = flow.on(Query, Agent("classify", steps=[Classify()]))

    def key(classified: Classified) -> str:
        return classified.kind

    fast = Agent("fast", steps=[AnswerFor()])
    general = Agent("general", steps=[AnswerFor()])
    agents = flow.branch(
        on=Classified, key=key, cases={"billing": fast, "general": general}
    )

    assert [agent.name for agent in agents] == ["billing", "general"]
    assert all(classified is not None for classified in (classify, *agents))


def test_flow_rejects_duplicate_agent_names():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    flow.on(Query, Agent("same", steps=[Classify()]))
    with pytest.raises(ValueError, match="used more than once"):
        flow.on(Classified, Agent("same", steps=[AnswerFor()]))


def test_flow_requires_agents():
    with pytest.raises(ValueError, match="has no groups"):
        Application(Pipeline())


def test_agent_delegates_to_the_original_agent():
    seen: list[str] = []

    class Stateful(Agent):
        def __init__(self, label: str):
            self.label = label
            super().__init__("stateful", steps=[])

        async def run(self, event, context):
            seen.append(self.label)

    flow = Pipeline(seed_type=Query)
    flow.on(Query, Stateful("kept"))

    asyncio.run(Application(flow).arun(Query(text="x")))

    assert seen == ["kept"]


def test_branch_only_wakes_the_matching_case():
    class TaggedAnswer(Step):
        produces = (Answer,)

        def __init__(self, tag: str) -> None:
            self.tag = tag

        async def run(self, classified: Classified) -> Answer:
            return Answer(text=f"{self.tag}:{classified.kind}")

    flow = Pipeline(seed_type=Query, answer_type=Answer, name="branching")
    flow.on(Query, Agent("classify", steps=[Classify()]))
    flow.branch(
        on=Classified,
        key=lambda classified: classified.kind,
        cases={
            "billing": Agent("billing", steps=[TaggedAnswer("billing")]),
            "general": Agent("general", steps=[TaggedAnswer("general")]),
        },
    )

    result = Application(flow).run(Query(text="invoice 42"))

    assert result.latest(Answer).data.text == "billing:billing"


class _Fragment:
    """A tiny flow fragment: two phases, each with its own wake artifact."""

    def pipeline_groups(
        self, *, name: str, consumes: object | None = None
    ) -> list[Agent]:
        return [
            Agent(
                Agent(f"{name}:classify", steps=[Classify()]),
                on=[Query],
                name=f"{name}:classify",
            ),
            Agent(
                Agent(f"{name}:answer", steps=[AnswerFor()]),
                on=[Classified],
                name=f"{name}:answer",
            ),
        ]


class _LegacyFragment:
    """A fragment written against the old `pipeline_agents` hook."""

    def pipeline_agents(
        self, *, name: str, consumes: object | None = None
    ) -> list[Agent]:
        return [
            Agent(
                Agent(f"{name}:classify", steps=[Classify()]),
                on=[Query],
                name=f"{name}:classify",
            ),
        ]


def test_flow_accepts_the_legacy_pipeline_agents_fragment():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="legacy")
    mounted = flow.on(Query, _LegacyFragment(), name="inner")

    assert [agent.name for agent in mounted] == ["inner:classify"]


def test_flow_mount_composes_a_fragment():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="mounted")
    fragment = _Fragment()

    assert isinstance(fragment, PipelineFragment)
    assert fragment.pipeline_groups(name="x", consumes=Query)

    mounted = flow.on(Query, fragment, name="inner")
    assert [agent.name for agent in mounted] == [
        "inner:classify",
        "inner:answer",
    ]
    assert [agent.name for agent in flow.agents] == [
        "inner:classify",
        "inner:answer",
    ]


def test_flow_mount_prefixes_names_and_rejects_duplicates():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    mount = Agent("answer", steps=[AnswerFor()])
    renamed = flow.on(Classified, mount, prefix="sub")
    assert [renamed.name] == ["sub:answer"]

    with pytest.raises(ValueError, match="used more than once"):
        flow.on(Query, _Fragment(), name="inner")
        flow.on(Query, _Fragment(), name="inner")


def test_flow_mount_accepts_a_step():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    mounted = flow.on(Query, Classify())

    assert [mounted.name] == ["Classify"]
    result = Application(flow).run(Query(text="invoice 42"))
    assert result.latest(Classified).data.kind == "billing"


def test_flow_stage_builds_a_staged_pipeline():

    flow = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    with flow.stage("collect", wake="turn"):
        flow.on(Query, Agent("classify", steps=[Classify()]))
    with flow.stage("answer", wake="context"):
        flow.on(Classified, Agent("answer", steps=[AnswerFor()]))

    pipeline = flow

    assert isinstance(pipeline, Pipeline)
    assert [stage.name for stage in pipeline.stages] == ["collect", "answer"]
    assert [stage.wake for stage in pipeline.stages] == ["turn", "context"]
    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_supports_direct_bind_and_mount():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    collect = flow.stage("collect")
    collect.on(Query, Agent("classify", steps=[Classify()]))
    answer = flow.stage("answer")
    answer.on(Classified, Agent("answer", steps=[AnswerFor()]))

    pipeline = flow

    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_rejects_mixing_with_flat_agents():
    flow = Pipeline(seed_type=Query)
    flow.on(Query, Agent("classify", steps=[Classify()]))

    with pytest.raises(ValueError, match="flat groups"):
        flow.stage("collect")

    staged = Pipeline(seed_type=Query)
    with staged.stage("collect"):
        staged.on(Query, Agent("classify", steps=[Classify()]))

    with pytest.raises(ValueError, match="uses stages"):
        staged.on(Classified, Agent("answer", steps=[AnswerFor()]))


def test_flow_stage_rejects_empty_stage_and_duplicate_names():
    flow = Pipeline(seed_type=Query)
    with flow.stage("collect"):
        flow.on(Query, Agent("classify", steps=[Classify()]))
    with flow.stage("empty"):
        pass

    with pytest.raises(ValueError, match="have no groups"):
        Application(flow)

    duplicate = Pipeline(seed_type=Query)
    with duplicate.stage("collect"):
        duplicate.on(Query, Agent("classify", steps=[Classify()]))
    with pytest.raises(ValueError, match="used more than once"):
        duplicate.stage("collect")


def test_agent_can_be_built_from_steps_and_mounted():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="qa")
    group = Agent(
        steps=[Classify(), AnswerFor()], on=[Query, Classified], name="group", timeout=5
    )

    flow.mount(group)

    assert flow.agents == [group]
    assert group.timeout == 5
    assert [step.name for step in group.steps] == ["Classify", "AnswerFor"]
    assert Application(flow).run(Query(text="invoice")).latest(Answer).data.text == (
        "billing"
    )


def test_pipeline_agent_accepts_a_prebuilt_agent():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer, name="prebuilt")
    inner = Agent(steps=[Classify()], on=[Consume(Query)], name="classify")

    mounted = pipeline.mount(inner)[0]

    assert mounted.name == "classify"
    assert [c.artifact_type for c in mounted.consumes] == [Query]
