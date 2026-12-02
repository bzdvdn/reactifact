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
    reads = (Query,)

    async def run(self, query: Query) -> Classified:
        return Classified(kind="billing" if "invoice" in query.text else "general")


class AnswerFor(Step):
    produces = (Answer,)
    reads = (Classified,)

    async def run(self, classified: Classified) -> Answer:
        return Answer(text=classified.kind)


def test_flow_binds_and_builds_a_pipeline():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="qa")
    classify = flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)
    flow.agent(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    app = Application(flow)

    assert app.agents == [classify, app.agents[1]]
    assert app.agents == [classify, app.agents[1]]
    assert app.pipeline is not None
    result = app.run(Query(text="invoice 42"))
    assert result.latest(Answer).data.text == "billing"


def test_flow_branch_is_a_reaction_condition():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="branched")
    classify = flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)

    def key(classified: Classified) -> str:
        return classified.kind

    fast = Agent("fast", steps=[AnswerFor()])
    general = Agent("general", steps=[AnswerFor()])
    agents = flow.branch(
        on=Classified, key=key, cases={"billing": fast, "general": general}
    )

    assert [binding.name for binding in agents] == ["billing", "general"]
    assert all(classified is not None for classified in (classify, *agents))


def test_flow_rejects_duplicate_agent_names():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    flow.agent(Agent("same", steps=[Classify()]), consumes=Query)
    with pytest.raises(ValueError, match="used more than once"):
        flow.agent(Agent("same", steps=[AnswerFor()]), consumes=Classified)


def test_flow_requires_bindings():
    with pytest.raises(ValueError, match="has no agents"):
        Application(Pipeline())


def test_binding_delegates_to_the_original_agent():
    seen: list[str] = []

    class Stateful(Agent):
        def __init__(self, label: str):
            self.label = label
            super().__init__("stateful", steps=[])

        async def run(self, event, context):
            seen.append(self.label)

    flow = Pipeline(seed_type=Query)
    flow.agent(Stateful("kept"), consumes=Query)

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
    flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)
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

    def pipeline_agents(
        self, *, name: str, consumes: object | None = None
    ) -> list[Agent]:
        return [
            Agent(
                Agent(f"{name}:classify", steps=[Classify()]),
                consumes=[Query],
                name=f"{name}:classify",
            ),
            Agent(
                Agent(f"{name}:answer", steps=[AnswerFor()]),
                consumes=[Classified],
                name=f"{name}:answer",
            ),
        ]


def test_flow_mount_composes_a_fragment():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="mounted")
    fragment = _Fragment()

    assert isinstance(fragment, PipelineFragment)
    assert fragment.pipeline_agents(name="x", consumes=Query)

    mounted = flow.mount(fragment, name="inner")
    assert [binding.name for binding in mounted] == [
        "inner:classify",
        "inner:answer",
    ]
    assert [binding.name for binding in flow.agents] == [
        "inner:classify",
        "inner:answer",
    ]


def test_flow_mount_prefixes_names_and_rejects_duplicates():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    mount = Agent("answer", steps=[AnswerFor()])
    renamed = flow.mount(mount, consumes=Classified, prefix="sub")
    assert [binding.name for binding in renamed] == ["sub:answer"]

    with pytest.raises(ValueError, match="used more than once"):
        flow.mount(_Fragment(), name="inner")
        flow.mount(_Fragment(), name="inner")


def test_flow_mount_accepts_a_step():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    mounted = flow.mount(Classify(), consumes=Query)

    assert [binding.name for binding in mounted] == ["Classify"]
    result = Application(flow).run(Query(text="invoice 42"))
    assert result.latest(Classified).data.kind == "billing"


def test_flow_stage_builds_a_staged_pipeline():

    flow = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    with flow.stage("collect", wake="turn"):
        flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)
    with flow.stage("answer", wake="context"):
        flow.agent(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    pipeline = flow

    assert isinstance(pipeline, Pipeline)
    assert [stage.name for stage in pipeline.stages] == ["collect", "answer"]
    assert [stage.wake for stage in pipeline.stages] == ["turn", "context"]
    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_supports_direct_bind_and_mount():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    collect = flow.stage("collect")
    collect.agent(Agent("classify", steps=[Classify()]), consumes=Query)
    answer = flow.stage("answer")
    answer.mount(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    pipeline = flow

    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_rejects_mixing_with_flat_bindings():
    flow = Pipeline(seed_type=Query)
    flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)

    with pytest.raises(ValueError, match="flat agents"):
        flow.stage("collect")

    staged = Pipeline(seed_type=Query)
    with staged.stage("collect"):
        staged.agent(Agent("classify", steps=[Classify()]), consumes=Query)

    with pytest.raises(ValueError, match="uses stages"):
        staged.agent(Agent("answer", steps=[AnswerFor()]), consumes=Classified)


def test_flow_stage_rejects_empty_stage_and_duplicate_names():
    flow = Pipeline(seed_type=Query)
    with flow.stage("collect"):
        flow.agent(Agent("classify", steps=[Classify()]), consumes=Query)
    with flow.stage("empty"):
        pass

    with pytest.raises(ValueError, match="have no agents"):
        Application(flow)

    duplicate = Pipeline(seed_type=Query)
    with duplicate.stage("collect"):
        duplicate.agent(Agent("classify", steps=[Classify()]), consumes=Query)
    with pytest.raises(ValueError, match="used more than once"):
        duplicate.stage("collect")


def test_binding_can_be_built_from_steps_and_mounted():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="qa")
    group = Agent(
        steps=[Classify(), AnswerFor()],
        consumes=[Query, Classified],
        name="group",
        timeout=5,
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
    inner = Agent(
        steps=[Classify()],
        consumes=[Consume(Query)],
        name="classify",
    )

    mounted = pipeline.agent(inner)

    assert mounted.name == "classify"
    assert [c.artifact_type for c in mounted.consumes] == [Query]


def test_pipeline_bind_remains_a_compatibility_alias():
    pipeline = Pipeline(seed_type=Query, answer_type=Answer, name="alias")

    mounted = pipeline.bind(Classify(), consumes=Query)

    assert mounted.name == "Classify"
    assert mounted.consumes[0].artifact_type is Query
