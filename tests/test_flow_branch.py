"""`Pipeline.branch`: gate case groups by one artifact field."""

from __future__ import annotations

import asyncio
from enum import StrEnum

import pytest
from pydantic import BaseModel
from reactifact import Consume, Context, Event, EventType
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact._step import Step
from reactifact.contracts import describe_contracts
from reactifact.runtime import Runtime
from reactifact.tracing import Tracer
from reactifact.validate import validate_contracts
from reactifact.viz import blueprint


class ResearchTurn(BaseModel):
    query_id: str
    domain: str


class Answer(BaseModel):
    text: str


class SearchDone(BaseModel):
    text: str


class _SearchStep(Step):
    select = (ResearchTurn,)
    produces = (SearchDone,)

    async def run(self, turn: ResearchTurn) -> SearchDone:
        return SearchDone(text=f"search:{turn.query_id}")


class _ConsumeSearch(Step):
    select = (SearchDone,)
    produces = (Answer,)

    async def run(self, done: SearchDone) -> Answer:
        return Answer(text=done.text)


class _FailStep(Step):
    produces = (Answer,)
    select = (ResearchTurn,)

    async def run(self, turn: ResearchTurn) -> Answer:
        raise ValueError("boom")


class _FallbackAnswer(Step):
    produces = (Answer,)

    async def run(self) -> Answer:
        return Answer(text="fallback")


class _Case(Step):
    produces = (Answer,)
    select = (ResearchTurn,)

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        super().__init__()

    async def run(self, turn: ResearchTurn, effects) -> None:
        effects.create(Answer(text=f"{self.prefix}:{turn.query_id}"))


def _group(prefix: str) -> Group:
    return Group(name=prefix, steps=[_Case(prefix)])


def _flow() -> Pipeline:
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
    )
    return flow


def test_branch_runs_only_the_matching_case():
    context = Context()
    context.create(ResearchTurn(query_id="q1", domain="rag"))
    context.create(ResearchTurn(query_id="q2", domain="meta"))

    asyncio.run(Runtime(context, groups=_flow().groups).arun())

    assert {a.data.text for a in context.list_artifacts(Answer)} == {
        "rag:q1",
        "meta:q2",
    }


def test_branch_exposes_its_cases_and_outputs():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    agents = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
    )

    assert [agent.name for agent in agents] == ["rag", "meta"]
    (branch,) = flow.branches
    assert branch.name == "qa"
    assert set(branch.cases) == {"rag", "meta"}
    assert branch.outputs["rag"] == frozenset({Answer})
    assert branch.outputs["meta"] == frozenset({Answer})


def test_branch_accepts_raw_steps():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    agents = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _Case("rag"), "meta": _Case("meta")},
    )

    assert [agent.name for agent in agents] == ["rag", "meta"]

    context = Context()
    context.create(ResearchTurn(query_id="q", domain="rag"))
    asyncio.run(Runtime(context, groups=flow.groups).arun())

    assert [answer.data.text for answer in context.list_artifacts(Answer)] == ["rag:q"]


def test_branch_default_covers_unknown_values():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
        default="rag",
    )
    context = Context()
    context.create(ResearchTurn(query_id="q", domain="other"))

    asyncio.run(Runtime(context, groups=flow.groups).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["rag:q"]


def test_branch_preserves_downstream_triggers():
    agent = Group(
        "pipeline",
        steps=[_SearchStep(), _ConsumeSearch()],
    )
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"pipeline": agent},
    )
    context = Context()
    context.create(ResearchTurn(query_id="q1", domain="pipeline"))

    asyncio.run(Runtime(context, groups=flow.groups).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["search:q1"]


def test_multiple_producers_are_normal_in_a_reactive_graph():
    report = validate_contracts(groups=_flow().groups)
    assert not any(issue.code == "ambiguous_producer" for issue in report.warnings)

    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": [_group("a"), _group("b")]},
    )
    report = validate_contracts(groups=flow.groups)
    assert not any(issue.code == "ambiguous_producer" for issue in report.warnings)


def test_branch_requires_a_known_default():
    with pytest.raises(ValueError, match="default"):
        Pipeline().branch(
            on=ResearchTurn,
            key=lambda turn: turn.domain,
            cases={"rag": _group("rag")},
            default="meta",
        )


def test_branch_preserves_group_metadata():
    fallback = _FallbackAnswer()
    inner = Group(
        Group(
            "inner",
            steps=[_FailStep()],
            capabilities=("llm",),
            concurrency_limit=2,
            fallback=fallback,
            fallback_on=(ValueError,),
        ),
        on=[Consume(ResearchTurn)],
    )
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    (routed,) = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"pipeline": inner},
    )

    assert routed is not inner
    assert routed.steps == inner.steps
    assert routed.name == "pipeline"
    assert routed.capabilities == inner.capabilities
    assert routed.concurrency_limit == inner.concurrency_limit
    assert routed.fallback_step is fallback
    assert routed.fallback_on == (ValueError,)
    assert routed.fallback_skip == inner.fallback_skip
    assert any(consume.artifact_type is ResearchTurn for consume in routed.consumes)

    context = Context()
    context.create(ResearchTurn(query_id="q1", domain="pipeline"))
    assert [a.data.query_id for a in routed.collect_inputs(context)] == ["q1"]


def test_branch_keeps_fallback():
    inner = Group(
        Group("inner", steps=[_FailStep()], fallback=_FallbackAnswer()),
        on=[Consume(ResearchTurn)],
    )
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"pipeline": inner},
    )
    context = Context()
    context.create(ResearchTurn(query_id="q1", domain="pipeline"))

    asyncio.run(Runtime(context, groups=flow.groups).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["fallback"]


def test_branch_reports_values_without_a_case_or_default():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    (agent, _) = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
    )
    context = Context()
    artifact = context.create(ResearchTurn(query_id="q", domain="other"))
    event = Event(EventType.ARTIFACT_CREATED, ResearchTurn, artifact.id)

    assert agent.branch_unmatched(event, context) == ("qa", "other")


def test_runtime_records_branch_unmatched_decision():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
    )
    context = Context()
    context.create(ResearchTurn(query_id="q", domain="other"))

    runtime = Runtime(context, groups=flow.groups, tracer=Tracer())
    asyncio.run(runtime.arun())

    assert any(decision.code == "branch_unmatched" for decision in runtime.decisions)


def test_describe_includes_branch_metadata():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
        default="rag",
    )

    report = flow.describe()

    (branch,) = report.branches
    assert branch.name == "qa"
    assert branch.on == "ResearchTurn"
    assert branch.default == "rag"
    assert [case.case for case in branch.cases] == ["rag", "meta"]
    assert branch.cases[0].outputs == ("Answer",)
    assert "branches" in report.to_dict()
    assert "## Branches" in report.to_markdown()
    assert "subgraph B0" in report.to_mermaid()
    assert "subgraph B0" in flow.mermaid()


class Domain(StrEnum):
    RAG = "rag"
    META = "meta"
    OTHER = "other"


class DomainTurn(BaseModel):
    query_id: str
    domain: Domain


class _DomainCase(Step):
    produces = (Answer,)
    select = (DomainTurn,)

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        super().__init__()

    async def run(self, turn: DomainTurn, effects) -> None:
        effects.create(Answer(text=f"{self.prefix}:{turn.query_id}"))


def _domain_group(prefix: str) -> Group:
    return Group(name=prefix, steps=[_DomainCase(prefix)])


def test_branch_accepts_enum_cases_and_labels_them_by_value():
    flow = Pipeline(seed_type=DomainTurn, answer_type=Answer, name="qa")
    agents = flow.branch(
        on=DomainTurn,
        key=lambda turn: turn.domain,
        cases={Domain.RAG: _domain_group("rag"), Domain.META: _domain_group("meta")},
        default=Domain.RAG,
    )

    assert [agent.name for agent in agents] == ["rag", "meta"]
    (branch,) = flow.branches
    assert branch.default is Domain.RAG

    report = describe_contracts(agents, branches=flow.branches)
    contract = report.branches[0]
    assert [case.case for case in contract.cases] == ["rag", "meta"]
    assert contract.default == "rag"
    assert [case.default for case in contract.cases] == [True, False]
    assert '"case": "rag"' in report.to_json()
    assert "rag" in report.to_html()

    context = Context()
    context.create(DomainTurn(query_id="q", domain=Domain.META))
    asyncio.run(Runtime(context, groups=flow.groups).arun())
    assert [a.data.text for a in context.list_artifacts(Answer)] == ["meta:q"]


def test_branch_key_may_return_the_enum_value():
    flow = Pipeline(seed_type=DomainTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=DomainTurn,
        key=lambda turn: turn.domain.value,
        cases={Domain.RAG: _domain_group("rag")},
    )

    context = Context()
    context.create(DomainTurn(query_id="q", domain=Domain.RAG))
    asyncio.run(Runtime(context, groups=flow.groups).arun())
    assert [a.data.text for a in context.list_artifacts(Answer)] == ["rag:q"]


def test_branch_default_accepts_an_enum_value_and_names_use_it():
    flow = Pipeline(seed_type=DomainTurn, answer_type=Answer, name="qa")
    agents = flow.branch(
        on=DomainTurn,
        key=lambda turn: turn.domain,
        cases={Domain.RAG: _domain_group("rag"), Domain.META: _domain_group("meta")},
        default="rag",
        names={"rag": "retrieval"},
    )

    assert agents[0].name == "retrieval"
    assert flow.branches[0].default is Domain.RAG

    context = Context()
    context.create(DomainTurn(query_id="q", domain=Domain.OTHER))
    asyncio.run(Runtime(context, groups=flow.groups).arun())
    assert [a.data.text for a in context.list_artifacts(Answer)] == ["rag:q"]

    graph = blueprint(flow.groups, branches=flow.branches)
    assert "retrieval" in graph
    assert "default rag" in graph


def test_branch_rejects_mixed_enum_case_types():
    flow = Pipeline(seed_type=DomainTurn, answer_type=Answer, name="qa")
    with pytest.raises(ValueError, match="do not mix"):
        flow.branch(
            on=DomainTurn,
            key=lambda turn: turn.domain,
            cases={Domain.RAG: _domain_group("rag"), "meta": _domain_group("meta")},
        )
