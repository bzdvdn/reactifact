"""`Pipeline` wiring: pure agents plus artifact-driven bindings."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Agent, Application, Binding, Pipeline, Step
from reactifact.pipeline import PipelineFragment


class Query(BaseModel):
    text: str


class Classified(BaseModel):
    kind: str


class Answer(BaseModel):
    text: str


class Classify(Step[Classified]):
    reads = (Query,)

    async def run(self, query: Query) -> Classified:
        return Classified(kind="billing" if "invoice" in query.text else "general")


class AnswerFor(Step[Answer]):
    reads = (Classified,)

    async def run(self, classified: Classified) -> Answer:
        return Answer(text=classified.kind)


def test_flow_binds_and_builds_a_pipeline():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="qa")
    classify = flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)
    flow.bind(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    app = Application(flow)

    assert app.bindings == [classify, app.bindings[1]]
    assert app.agents == [classify.agent, app.agents[1]]
    assert app.pipeline is not None
    result = app.run(Query(text="invoice 42"))
    assert result.latest(Answer).data.text == "billing"


def test_flow_branch_is_a_reaction_condition():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="branched")
    classify = flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)

    def key(classified: Classified) -> str:
        return classified.kind

    fast = Agent("fast", steps=[AnswerFor()])
    general = Agent("general", steps=[AnswerFor()])
    bindings = flow.branch(
        on=Classified, key=key, cases={"billing": fast, "general": general}
    )

    assert [binding.name for binding in bindings] == ["billing", "general"]
    assert all(classified is not None for classified in (classify, *bindings))


def test_flow_rejects_duplicate_agent_names():
    flow = Pipeline(seed_type=Query, answer_type=Answer)
    flow.bind(Agent("same", steps=[Classify()]), consumes=Query)
    with pytest.raises(ValueError, match="used more than once"):
        flow.bind(Agent("same", steps=[AnswerFor()]), consumes=Classified)


def test_flow_requires_bindings():
    with pytest.raises(ValueError, match="has no bindings"):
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
    flow.bind(Stateful("kept"), consumes=Query)

    asyncio.run(Application(flow).arun(Query(text="x")))

    assert seen == ["kept"]


def test_branch_only_wakes_the_matching_case():
    class TaggedAnswer(Step[Answer]):
        def __init__(self, tag: str) -> None:
            self.tag = tag

        async def run(self, classified: Classified) -> Answer:
            return Answer(text=f"{self.tag}:{classified.kind}")

    flow = Pipeline(seed_type=Query, answer_type=Answer, name="branching")
    flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)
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

    def pipeline_bindings(
        self, *, name: str, consumes: object | None = None
    ) -> list[Binding]:
        return [
            Binding(
                Agent(f"{name}:classify", steps=[Classify()]),
                consumes=[Query],
                name=f"{name}:classify",
            ),
            Binding(
                Agent(f"{name}:answer", steps=[AnswerFor()]),
                consumes=[Classified],
                name=f"{name}:answer",
            ),
        ]


def test_flow_mount_composes_a_fragment():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="mounted")
    fragment = _Fragment()

    assert isinstance(fragment, PipelineFragment)
    assert fragment.pipeline_bindings(name="x", consumes=Query)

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
        flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)
    with flow.stage("answer", wake="context"):
        flow.bind(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    pipeline = flow

    assert isinstance(pipeline, Pipeline)
    assert [stage.name for stage in pipeline.stages] == ["collect", "answer"]
    assert [stage.wake for stage in pipeline.stages] == ["turn", "context"]
    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_supports_direct_bind_and_mount():
    flow = Pipeline(seed_type=Query, answer_type=Answer, name="staged")
    collect = flow.stage("collect")
    collect.bind(Agent("classify", steps=[Classify()]), consumes=Query)
    answer = flow.stage("answer")
    answer.mount(Agent("answer", steps=[AnswerFor()]), consumes=Classified)

    pipeline = flow

    assert [agent.name for agent in pipeline.agents] == ["classify", "answer"]


def test_flow_stage_rejects_mixing_with_flat_bindings():
    flow = Pipeline(seed_type=Query)
    flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)

    with pytest.raises(ValueError, match="flat bindings"):
        flow.stage("collect")

    staged = Pipeline(seed_type=Query)
    with staged.stage("collect"):
        staged.bind(Agent("classify", steps=[Classify()]), consumes=Query)

    with pytest.raises(ValueError, match="uses stages"):
        staged.bind(Agent("answer", steps=[AnswerFor()]), consumes=Classified)


def test_flow_stage_rejects_empty_stage_and_duplicate_names():
    flow = Pipeline(seed_type=Query)
    with flow.stage("collect"):
        flow.bind(Agent("classify", steps=[Classify()]), consumes=Query)
    with flow.stage("empty"):
        pass

    with pytest.raises(ValueError, match="have no bindings"):
        Application(flow)

    duplicate = Pipeline(seed_type=Query)
    with duplicate.stage("collect"):
        duplicate.bind(Agent("classify", steps=[Classify()]), consumes=Query)
    with pytest.raises(ValueError, match="used more than once"):
        duplicate.stage("collect")
