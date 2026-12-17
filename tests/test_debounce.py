import asyncio

from pydantic import BaseModel
from reactifact import Consume, Context, Patch
from reactifact._group import Group
from reactifact._step import Step
from reactifact.budget import Budget
from reactifact.runtime import Runtime


class Evidence(BaseModel):
    text: str


class Marker(BaseModel):
    tag: str


class Collected(BaseModel):
    texts: list[str]


class RecordCollected(Step):
    artifact_type = Collected

    async def run(self, call):
        call.effects.create(
            Collected(
                texts=sorted(
                    i.data.text for i in call.inputs if isinstance(i.data, Evidence)
                )
            )
        )


class DebouncedCollector(Group):
    steps = [RecordCollected()]


class NonDebouncedCollector(Group):
    steps = [RecordCollected()]


class MixedAgent(Group):
    """Evidence is debounced, Marker isn't — proves debounce is scoped to
    the `Consume` it's set on, not the whole agent."""

    steps = [RecordCollected()]


def test_debounce_collapses_multiple_events_into_one_run():
    """A fan-out step creating three Evidence artifacts in one batch (before
    the next generation drains events) wakes the agent once, not three
    times — and the single run sees all three via `inputs`, not just the
    last one via `event`."""
    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[Group(DebouncedCollector(), on=[Consume(Evidence, debounce=True)])],
    )

    ctx.create(Evidence(text="a"))
    ctx.create(Evidence(text="b"))
    ctx.create(Evidence(text="c"))
    runs = asyncio.run(runtime.arun_once())

    assert runs == 1
    collected = ctx.list_artifacts(Collected)
    assert len(collected) == 1
    assert collected[0].data.texts == ["a", "b", "c"]


def test_without_debounce_each_event_runs_separately():
    """Baseline: same setup, no `debounce=True` — proves the collapsing
    above is what `debounce` does, not some other effect of the batch."""
    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[Group(NonDebouncedCollector(), on=[Consume(Evidence)])],
    )

    ctx.create(Evidence(text="a"))
    ctx.create(Evidence(text="b"))
    runs = asyncio.run(runtime.arun_once())

    assert runs == 2
    assert len(ctx.list_artifacts(Collected)) == 2


def test_debounce_is_scoped_to_its_own_consume_not_the_whole_group():
    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[
            Group(MixedAgent(), on=[Consume(Evidence, debounce=True), Consume(Marker)])
        ],
    )

    ctx.create(Evidence(text="a"))
    ctx.create(Evidence(text="b"))
    ctx.create(Marker(tag="m1"))
    ctx.create(Marker(tag="m2"))
    runs = asyncio.run(runtime.arun_once())

    # the two Evidence events collapse into one run; the two Marker events
    # each run separately (not debounced) -> 1 + 2 = 3
    assert runs == 3


def test_debounced_run_counts_as_one_against_max_runs_budget():
    """The whole point of debouncing: three events must cost one run
    against `max_runs`, not three."""
    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[Group(DebouncedCollector(), on=[Consume(Evidence, debounce=True)])],
    )

    ctx.create(Evidence(text="a"))
    ctx.create(Evidence(text="b"))
    ctx.create(Evidence(text="c"))
    runs = asyncio.run(runtime.arun_once(Budget(max_runs=1)))

    assert runs == 1
    assert len(ctx.list_artifacts(Collected)) == 1


def test_mixed_debounced_and_non_debounced_match_for_one_event_is_not_debounced():
    context = Context()
    runtime = Runtime(
        context,
        groups=[
            Group(
                MixedAgent(),
                on=[Consume(Evidence, debounce=True), Consume(Evidence)],
            )
        ],
    )
    context.create(Evidence(text="a"))
    context.create(Evidence(text="b"))

    runs = asyncio.run(runtime.arun_once())

    assert runs == 2
    assert len(context.list_artifacts(Collected)) == 2


class LastSeen(BaseModel):
    text: str


class LastWinsAgent(Group):
    async def run(self, event, context):
        item = context.get(event.artifact_id)
        if item is None:
            return None
        return Patch().create(LastSeen(text=item.data.text))


def test_debounced_last_matching_event_in_the_batch_wins():
    context = Context()
    runtime = Runtime(
        context,
        groups=[Group(LastWinsAgent(), on=[Consume(Evidence, debounce=True)])],
    )
    context.create(Evidence(text="first"))
    context.create(Evidence(text="second"))
    context.create(Evidence(text="third"))

    runs = asyncio.run(runtime.arun_once())

    assert runs == 1
    seen = context.latest(LastSeen)
    assert seen is not None
    assert seen.data.text == "third"
