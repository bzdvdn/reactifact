"""Execution-contract checks for docs/en/scheduler-semantics.md.

These are intentionally narrow assertions on ordering, snapshot/barrier
behavior, no-op/idempotent state transitions, budget precedence and quiescence.
The rest of the contract suite lives in test_scheduler.py (Scheduler),
test_concurrency.py, test_budget.py, test_debounce.py, test_runtime_errors.py
and test_durability_e2e.py; together they keep the specification from silently
drifting from the code.
"""

import asyncio

from pydantic import BaseModel
from reactifact import Consume, Context, Patch
from reactifact._group import Group
from reactifact.budget import Budget, RunOutcome
from reactifact.events import EventType
from reactifact.runtime import Runtime


class Item(BaseModel):
    value: int


class Other(BaseModel):
    text: str


# --- ordering: commit order is work order, not completion order ------------- #


def test_commit_order_is_work_order_under_parallel_dispatch():
    """Lower `priority` commits first even when it finishes last."""

    class Slow(Group):
        name = "slow"
        priority = 0

        async def run(self, event, context):
            await asyncio.sleep(0.05)  # finishes after Fast
            return Patch().create(Other(text="slow"))

    class Fast(Group):
        name = "fast"
        priority = 1

        async def run(self, event, context):
            return Patch().create(Other(text="fast"))

    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[
            Group(Fast(), on=[Consume(Item)]),
            Group(Slow(), on=[Consume(Item)]),
        ],
        max_concurrency=2,
    )
    ctx.create(Item(value=1))
    asyncio.run(runtime.arun())

    # results are gathered in work order, so commits land slow -> fast
    assert [commit.author for commit in ctx.history()] == ["slow", "fast"]


# --- atomic/idempotent state transitions ------------------------------------ #


def test_noop_update_emits_no_event_and_does_not_bump_version():
    ctx = Context()
    artifact = ctx.create(Item(value=1))
    ctx.drain_events()  # drop the creation event

    same = ctx.update(artifact.id, Item(value=1))  # identical data

    assert same is not None
    assert same.version == artifact.version  # no new version
    assert ctx.drain_events() == []  # no ARTIFACT_UPDATED, no cascade


def test_events_are_derived_from_commits_in_fifo_order():
    ctx = Context()
    ctx.create(Item(value=1))
    ctx.drain_events()
    artifact = ctx.create(Item(value=2))
    ctx.drain_events()

    ctx.update(artifact.id, Item(value=3))
    ctx.delete(artifact.id)

    assert [e.type for e in ctx.drain_events()] == [
        EventType.ARTIFACT_UPDATED,
        EventType.ARTIFACT_DELETED,
    ]


# --- quiescence ------------------------------------------------------------- #


def test_no_matching_agent_is_quiescence_zero_runs_and_completed():
    class ConsumesOther(Group):
        async def run(self, event, context):
            return None

    ctx = Context()
    ctx.create(Item(value=1))  # nothing consumes Item
    runtime = Runtime(ctx, groups=[Group(ConsumesOther(), on=[Consume(Other)])])

    assert asyncio.run(runtime.arun()) == 0
    assert runtime.outcome == RunOutcome.COMPLETED


# --- list order ------------------------------------------------------------- #


def test_list_artifacts_preserves_insertion_order():
    ctx = Context()
    ctx.create(Item(value=1))
    ctx.create(Other(text="a"))
    ctx.create(Item(value=2))

    assert [type(a.data).__name__ for a in ctx.list_artifacts()] == [
        "Item",
        "Other",
        "Item",
    ]
    assert [a.data.value for a in ctx.list_artifacts(Item)] == [1, 2]


def test_budget_slice_drops_remaining_work_without_requeueing_events():
    class Recorder(Group):
        async def run(self, event, context):
            item = context.get(event.artifact_id)
            if item is None:
                return None
            return Patch().create(Other(text=f"from:{item.data.value}"))

    ctx = Context()
    ctx.create(Item(value=1), id="item:1")
    ctx.create(Item(value=2), id="item:2")
    runtime = Runtime(
        ctx,
        groups=[Group(Recorder(), on=[Consume(Item)])],
        budget=Budget(max_runs=1),
    )

    runs = asyncio.run(runtime.arun())

    assert runs == 1
    assert runtime.outcome == RunOutcome.BUDGET_RUNS_EXCEEDED
    assert [item.data.text for item in ctx.list_artifacts(Other)] == ["from:1"]
    pending_ids = [event.artifact_id for event in ctx.pending_events()]
    assert "item:2" not in pending_ids


def test_budget_max_iterations_overrides_arun_argument():
    class Chain(Group):
        async def run(self, event, context):
            artifact = context.get(event.artifact_id)
            if artifact is None:
                return None
            if isinstance(artifact.data, Item):
                return Patch().create(Other(text=str(artifact.data.value)))
            return Patch().create(Item(value=int(artifact.data.text) + 1))

    ctx = Context()
    ctx.create(Item(value=1), id="item:1")
    runtime = Runtime(
        ctx,
        groups=[Group(Chain(), on=[Consume(Item), Consume(Other)])],
        budget=Budget(max_iterations=1),
    )

    total = asyncio.run(runtime.arun(max_iterations=10))

    assert total == 1
    assert runtime.last_stats is not None
    assert runtime.last_stats.iterations == 1
    assert runtime.outcome == RunOutcome.ITERATIONS_EXHAUSTED
