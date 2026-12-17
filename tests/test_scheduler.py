"""Contract tests for the optional `Scheduler` / `uncertainty_policy`."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import (
    Context,
    Event,
    EventType,
    FakeLLM,
    PendingQuestion,
    RuntimeResources,
)
from reactifact._group import Group
from reactifact._step import Step
from reactifact.scheduler import (
    Scheduler,
    relation_balance_metric,
    uncertainty_policy,
)


class Item(BaseModel):
    name: str


class Noop(Step):
    produces = ()

    async def run(self) -> None:
        return None


def _candidate(context: Context, name: str, *, answered: bool = False):
    group = Group(name, steps=[Noop()])
    if answered:
        artifact = context.create(
            PendingQuestion(question=name, answered=True, resolution="yes"),
            id=f"question:{name}",
        )
        event = Event(EventType.ARTIFACT_UPDATED, PendingQuestion, artifact.id)
    else:
        artifact = context.create(Item(name=name), id=f"item:{name}")
        event = Event(EventType.ARTIFACT_CREATED, Item, artifact.id)
    return (group, event, [])


def _names(work) -> list[str]:
    return [group.name for group, _, _ in work]


def test_metric_ranks_highest_first_and_keeps_stable_ties() -> None:
    context = Context()
    a = _candidate(context, "a")
    b = _candidate(context, "b")
    c = _candidate(context, "c")
    scores = {"a": 1.0, "b": 3.0, "c": 3.0}

    scheduler = Scheduler(metric=lambda _ctx, group, _event: scores[group.name])
    out = asyncio.run(scheduler(context, [a, b, c]))

    assert _names(out) == ["b", "c", "a"]


def test_filter_drops_matching_rules_but_no_starvation_keeps_all_if_empty() -> None:
    context = Context()
    a = _candidate(context, "a")
    b = _candidate(context, "b")
    c = _candidate(context, "c")

    def drop_a(_ctx, group, _event):
        return group.name != "a"

    scheduler = Scheduler(
        rules=[drop_a],
        metric=lambda _ctx, group, _event: {"a": 1.0, "b": 2.0, "c": 3.0}[group.name],
    )
    assert _names(asyncio.run(scheduler(context, [a, b, c]))) == ["c", "b"]

    starved = Scheduler(rules=[lambda *_args: False])
    assert _names(asyncio.run(starved(context, [a, b, c]))) == ["a", "b", "c"]


def test_hitl_resume_candidate_is_pinned_and_never_trimmed() -> None:
    context = Context()
    normal = _candidate(context, "normal")
    resume = _candidate(context, "resume", answered=True)
    other = _candidate(context, "other")

    scheduler = Scheduler(
        metric=lambda _ctx, group, _event: {
            "normal": 10.0,
            "resume": 0.0,
            "other": 5.0,
        }[group.name],
        rank_limit=1,
    )
    out = asyncio.run(scheduler(context, [normal, other, resume]))

    # Pinned candidate first; rank_limit applies to the ranked rest, never the pin.
    assert _names(out)[0] == "resume"
    assert len(out) == 2
    assert set(_names(out)) == {"resume", "normal"}


def test_llm_tie_break_reorders_close_top_pair_only() -> None:
    context = Context(resources=RuntimeResources(llm=FakeLLM('{"first": 1}')))
    a = _candidate(context, "a")
    b = _candidate(context, "b")
    c = _candidate(context, "c")
    scores = {"a": 2.0, "b": 1.0, "c": 0.0}

    scheduler = Scheduler(
        metric=lambda _ctx, group, _event: scores[group.name],
        llm_tie_break=1.0,
    )
    out = asyncio.run(scheduler(context, [a, b, c]))

    assert _names(out) == ["b", "a", "c"]


def test_llm_tie_break_skips_when_not_close_or_no_model() -> None:
    a = _candidate(Context(), "a")
    b = _candidate(Context(), "b")
    c = _candidate(Context(), "c")
    scores = {"a": 5.0, "b": 2.0, "c": 0.0}

    far = Scheduler(
        metric=lambda _ctx, group, _event: scores[group.name],
        llm_tie_break=1.0,
    )
    assert _names(asyncio.run(far(Context(), [a, b, c]))) == ["a", "b", "c"]

    close = Scheduler(
        metric=lambda _ctx, group, _event: scores[group.name],
        llm_tie_break=4.0,
    )
    assert _names(asyncio.run(close(Context(), [a, b, c]))) == ["a", "b", "c"]


def test_llm_tie_break_invalid_index_falls_back_to_deterministic_order() -> None:
    context = Context(resources=RuntimeResources(llm=FakeLLM('{"first": 99}')))
    a = _candidate(context, "a")
    b = _candidate(context, "b")
    scheduler = Scheduler(
        metric=lambda _ctx, group, _event: {"a": 2.0, "b": 1.0}[group.name],
        llm_tie_break=1.0,
    )
    assert _names(asyncio.run(scheduler(context, [a, b]))) == ["a", "b"]


def test_scheduler_single_candidate_and_uncertainty_factory() -> None:
    context = Context()
    a = _candidate(context, "a")
    scheduler = uncertainty_policy(rank_limit=2)
    assert asyncio.run(scheduler(context, [a])) == [a]
    assert isinstance(scheduler, Scheduler)


def test_relation_balance_metric_contradictions_rank_above_support() -> None:
    context = Context()
    supported = context.create(Item(name="supported"), id="item:supported")
    shaky = context.create(Item(name="shaky"), id="item:shaky")
    source = context.create(Item(name="source"), id="item:source")
    context.link(source.id, "supports", supported.id)
    context.link(source.id, "contradicts", shaky.id)
    metric = relation_balance_metric()

    group = Group("g", steps=[Noop()])
    supported_score = metric(
        context,
        group,
        Event(EventType.ARTIFACT_CREATED, Item, supported.id),
    )
    shaky_score = metric(
        context,
        group,
        Event(EventType.ARTIFACT_CREATED, Item, shaky.id),
    )
    assert shaky_score > supported_score
