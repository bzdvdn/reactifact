import asyncio

from pydantic import BaseModel
from reactifact import (
    Agent,
    AgentBinding,
    Consume,
    Context,
    Runtime,
    RuntimeResources,
    Step,
)
from reactifact.context_builder import HeuristicTokenCounter, TokenBudgetContextBuilder


class Item(BaseModel):
    text: str


class Seen(BaseModel):
    texts: list[str]


class RecordSeen(Step[Seen]):
    artifact_type = Seen

    async def run(self, call):
        call.effects.create(Seen(texts=[i.data.text for i in call.inputs]))


class Collector(Agent):
    steps = [RecordSeen()]


class Marker(BaseModel):
    """A trigger-only artifact with no meaningful text — the kind
    `exempt_types` is for."""


class RecordItemsOnly(Step[Seen]):
    artifact_type = Seen

    async def run(self, call):
        call.effects.create(
            Seen(texts=[i.data.text for i in call.inputs if isinstance(i.data, Item)])
        )


class MarkerAwareCollector(Agent):
    steps = [RecordItemsOnly()]


def test_heuristic_counter_overestimates_and_is_never_zero_for_nonempty_text():
    counter = HeuristicTokenCounter()
    assert counter.count("") == 0
    assert counter.count("x") >= 1
    # ~3.5 chars/token, not the more generous ~4 — a deliberately conservative estimate
    assert counter.count("x" * 35) >= 10


def test_no_builder_keeps_every_matching_artifact():
    ctx = Context()
    runtime = Runtime(ctx, agents=[AgentBinding(Collector(), consumes=[Consume(Item)])])
    ctx.create(Item(text="a"))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="b"))
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert sorted(seen.data.texts) == ["a", "b"]


def test_token_budget_keeps_prefix_by_recency():
    builder = TokenBudgetContextBuilder(max_tokens=5)
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(ctx, agents=[AgentBinding(Collector(), consumes=[Consume(Item)])])

    ctx.create(Item(text="x" * 50))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="y" * 50))
    asyncio.run(runtime.arun())

    # both items are 50 chars (way over a 5-token budget); only the newest
    # (y) is kept, the older (x) is truncated away
    seen = ctx.list_artifacts(Seen)[-1]
    assert seen.data.texts == ["y" * 50]


def test_token_budget_never_drops_to_zero_inputs():
    builder = TokenBudgetContextBuilder(max_tokens=1)
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(ctx, agents=[AgentBinding(Collector(), consumes=[Consume(Item)])])

    ctx.create(Item(text="a single item way over budget on its own"))
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert len(seen.data.texts) == 1


def test_provenance_reads_match_the_truncated_inputs():
    """Runtime._collect_reads and Agent._collect_inputs must agree: the
    commit's recorded reads reflect what the builder actually let through,
    not the pre-truncation candidate set."""
    builder = TokenBudgetContextBuilder(max_tokens=5)
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(ctx, agents=[AgentBinding(Collector(), consumes=[Consume(Item)])])

    ctx.create(Item(text="x" * 50))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="y" * 50))
    asyncio.run(runtime.arun())

    last_commit = ctx.commit_log()[-1]
    # one read for the triggering artifact (y) + the builder kept only y as
    # input too, deduped by Runtime._collect_reads -> exactly one read
    assert len(last_commit.reads) == 1


def test_custom_rank_key_overrides_recency():
    # build() always ranks highest-key-first (reverse=True, same convention
    # as the recency default where "newest" is the largest datetime) — so
    # "prefer the shortest text" is expressed as the negated length.
    builder = TokenBudgetContextBuilder(
        max_tokens=5,
        rank_key=lambda a: -len(a.data.text),
    )
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(ctx, agents=[AgentBinding(Collector(), consumes=[Consume(Item)])])

    ctx.create(Item(text="short"))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="a much longer piece of text"))
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert seen.data.texts == ["short"]


def test_exempt_types_never_cost_budget():
    builder = TokenBudgetContextBuilder(max_tokens=5, exempt_types=(Marker,))
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(
        ctx,
        agents=[
            AgentBinding(
                MarkerAwareCollector(), consumes=[Consume(Item), Consume(Marker)]
            )
        ],
    )

    ctx.create(Item(text="x" * 50))
    asyncio.run(runtime.arun())
    ctx.create(Marker())  # newest by recency — would otherwise starve Item out
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert seen.data.texts == ["x" * 50]


class Pinned(BaseModel):
    """A low-volume type with real content (unlike `Marker`) that must
    still survive the budget regardless of rank — the kind `min_keep` is
    for."""

    text: str


class MinKeepCollector(Agent):
    steps = [RecordSeen()]


def test_min_keep_reserves_a_slot_for_a_low_volume_type():
    """Without `min_keep`, the single older `Pinned` fact would be crowded
    out entirely by newer, higher-ranked `Item`s sharing the same budget —
    unlike `exempt_types`, `Pinned` still counts toward `max_tokens`; it's
    just guaranteed a reserved slot before the shared greedy fill runs."""
    builder = TokenBudgetContextBuilder(max_tokens=15, min_keep={Pinned: 1})
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(
        ctx,
        agents=[
            AgentBinding(MinKeepCollector(), consumes=[Consume(Item), Consume(Pinned)])
        ],
    )

    ctx.create(Pinned(text="pin"))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="a" * 50))
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert "pin" in seen.data.texts


def test_without_min_keep_the_same_scenario_starves_the_low_volume_type():
    """Baseline for the test above with the same setup, no `min_keep` — proves
    the reservation is what saved `Pinned`, not just budget headroom."""
    builder = TokenBudgetContextBuilder(max_tokens=15)
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(
        ctx,
        agents=[
            AgentBinding(MinKeepCollector(), consumes=[Consume(Item), Consume(Pinned)])
        ],
    )

    ctx.create(Pinned(text="pin"))
    asyncio.run(runtime.arun())
    ctx.create(Item(text="a" * 50))
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert "pin" not in seen.data.texts


def test_exempt_marker_does_not_consume_the_at_least_one_guarantee():
    """Before `exempt_types`, a marker ranked first (cost 0) still filled
    the "kept" list, so the *next* check compared against a non-empty
    `kept` and could reject the only real content — silently zeroing the
    agent's actual input even though "at least one artifact" was
    technically kept. `exempt_types` fixes this: the guarantee now applies
    to the first non-exempt (real) candidate specifically."""
    builder = TokenBudgetContextBuilder(max_tokens=1, exempt_types=(Marker,))
    ctx = Context(resources=RuntimeResources(context_builder=builder))
    runtime = Runtime(
        ctx,
        agents=[
            AgentBinding(
                MarkerAwareCollector(), consumes=[Consume(Item), Consume(Marker)]
            )
        ],
    )

    ctx.create(Item(text="a single item way over budget on its own"))
    asyncio.run(runtime.arun())
    ctx.create(Marker())
    asyncio.run(runtime.arun())

    seen = ctx.list_artifacts(Seen)[-1]
    assert len(seen.data.texts) == 1
