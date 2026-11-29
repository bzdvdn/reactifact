"""`Pipeline.branch`: gate case groups by one artifact field and validate exclusivity."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import Agent, Binding, Consume, Context, Pipeline, Step
from reactifact.runtime import Runtime
from reactifact.validate import validate_contracts


class ResearchTurn(BaseModel):
    query_id: str
    domain: str


class Answer(BaseModel):
    text: str


class SearchDone(BaseModel):
    text: str


class _SearchStep(Step[SearchDone]):
    reads = (ResearchTurn,)
    produces = (SearchDone,)

    async def run(self, turn: ResearchTurn) -> SearchDone:
        return SearchDone(text=f"search:{turn.query_id}")


class _ConsumeSearch(Step[Answer]):
    reads = (SearchDone,)
    produces = (Answer,)

    async def run(self, done: SearchDone) -> Answer:
        return Answer(text=done.text)


class _FailStep(Step[Answer]):
    reads = (ResearchTurn,)

    async def run(self, turn: ResearchTurn) -> Answer:
        raise ValueError("boom")


class _FallbackAnswer(Step[Answer]):
    produces = (Answer,)

    async def run(self) -> Answer:
        return Answer(text="fallback")


class _Case(Step[Answer]):
    reads = (ResearchTurn,)

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        super().__init__()

    async def run(self, turn: ResearchTurn, effects) -> None:
        effects.create(Answer(text=f"{self.prefix}:{turn.query_id}"))


def _group(prefix: str) -> Agent:
    return Agent(name=prefix, steps=[_Case(prefix)])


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

    asyncio.run(Runtime(context, bindings=_flow().bindings).arun())

    assert {a.data.text for a in context.list_artifacts(Answer)} == {
        "rag:q1",
        "meta:q2",
    }


def test_branch_exposes_visible_case_markers():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    bindings = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": _group("rag"), "meta": _group("meta")},
    )

    assert [binding.name for binding in bindings] == ["rag:rag", "meta:meta"]
    assert [binding.branch_case.case for binding in bindings] == ["rag", "meta"]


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

    asyncio.run(Runtime(context, bindings=flow.bindings).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["rag:q"]


def test_branch_preserves_downstream_triggers():
    agent = Agent(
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

    asyncio.run(Runtime(context, bindings=flow.bindings).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["search:q1"]


def test_validate_suppresses_distinct_cases_of_one_branch():
    report = validate_contracts(bindings=_flow().bindings)
    assert not any(issue.code == "ambiguous_producer" for issue in report.warnings)


def test_same_case_with_two_producers_still_warns():
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"rag": [_group("a"), _group("b")]},
    )
    report = validate_contracts(bindings=flow.bindings)
    assert any(issue.code == "ambiguous_producer" for issue in report.warnings)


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
    inner = Binding(
        Agent(
            "inner",
            steps=[_FailStep()],
            capabilities=("llm",),
            concurrency_limit=2,
            fallback=fallback,
            fallback_on=(ValueError,),
        ),
        consumes=[Consume(ResearchTurn)],
    )
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    (routed,) = flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"pipeline": inner},
    )

    assert routed.agent is inner.agent
    assert routed.name == "inner:pipeline"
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
    inner = Binding(
        Agent("inner", steps=[_FailStep()], fallback=_FallbackAnswer()),
        consumes=[Consume(ResearchTurn)],
    )
    flow = Pipeline(seed_type=ResearchTurn, answer_type=Answer, name="qa")
    flow.branch(
        on=ResearchTurn,
        key=lambda turn: turn.domain,
        cases={"pipeline": inner},
    )
    context = Context()
    context.create(ResearchTurn(query_id="q1", domain="pipeline"))

    asyncio.run(Runtime(context, bindings=flow.bindings).arun())

    assert [a.data.text for a in context.list_artifacts(Answer)] == ["fallback"]
