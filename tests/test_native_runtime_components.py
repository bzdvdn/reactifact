"""Native runtime components: selectors, context builders, errors, schedules,
unit normalization and the generation/stage loops."""

from __future__ import annotations

import asyncio
from enum import Enum
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from reactifact import Budget, Context, Flow
from reactifact.context_builder import (
    DefaultContextBuilder,
    HeuristicTokenCounter,
    TokenBudgetContextBuilder,
)
from reactifact.events import EventType
from reactifact.flow.compiled import CompiledGroup, CompiledNode
from reactifact.runtime import Runtime
from reactifact.runtime.errors import MissingInputError, MissingResourceError
from reactifact.runtime.loop import run_generations
from reactifact.runtime.schedule import (
    ReactiveSchedule,
    Schedule,
    Stage,
    StagedSchedule,
)
from reactifact.runtime.unit import normalize_groups
from reactifact.selector import Condition, Selector, describe_condition
from reactifact.validate import (
    ValidationError,
    ValidationIssue,
    ValidationReport,
    validate_contracts,
)


class Doc(BaseModel):
    kind: str = "note"
    status: str = "new"
    text: str = "hello"
    reviewer: str | None = None


class Other(BaseModel):
    text: str = "other"


def test_condition_ops_describe_and_serialization():
    ctx = Context()
    ready = ctx.create(Doc(kind="note", status="ready", reviewer="alice"))
    draft = ctx.create(Doc(kind="draft", status="new", reviewer=None))
    assert Condition.equals("status", "ready")(ready) is True
    assert Condition.equals("status", "ready")(draft) is False
    assert Condition.not_equals("status", "ready")(draft) is True
    assert Condition.in_("kind", ["note", "draft"])(ready) is True
    assert Condition.not_in("kind", ["x"])(ready) is True
    assert Condition.exists("reviewer")(ready) is True
    assert Condition.exists("reviewer")(draft) is False

    both = Condition.all_of(
        Condition.equals("status", "ready"), Condition.exists("reviewer")
    )
    either = Condition.any_of(
        Condition.equals("kind", "x"), Condition.equals("kind", "note")
    )
    neg = Condition.not_(Condition.equals("kind", "draft"))
    pred = Condition.predicate(lambda art: art.data.text == "hello", label="has text")
    assert both(ready) and either(ready) and neg(ready) and pred(ready)

    assert both.describe() == "(status == 'ready') and (reviewer exists)"
    assert either.describe() == "(kind == 'x') or (kind == 'note')"
    assert neg.describe() == "not (kind == 'draft')"
    assert pred.describe() == "has text"
    assert Condition.equals("status", "ready").describe() == "status == 'ready'"
    assert Condition.not_equals("status", "new").describe() == "status != 'new'"
    assert Condition.in_("kind", ["note"]).describe() == "kind in ['note']"
    assert Condition.not_in("kind", ["x"]).describe() == "kind not in ['x']"
    assert Condition.exists("reviewer").describe() == "reviewer exists"
    assert Condition.predicate(lambda art: True).describe() == "predicate"
    assert Condition.predicate(lambda art: True).to_dict() == {"op": "predicate"}
    assert Condition.predicate(lambda art: True, label="x").to_dict()["label"] == "x"

    assert both.to_dict()["children"]
    assert Condition.in_("status", ("ready", "new")).to_dict()["value"] == [
        "ready",
        "new",
    ]
    assert Condition.in_("status", {"a": 1}).to_dict()["op"] == "in"
    assert Condition.exists("reviewer").to_dict() == {
        "op": "exists",
        "field": "reviewer",
    }


def test_condition_errors_and_describe_paths():
    ctx = Context()
    doc = ctx.create(Doc())
    with pytest.raises(TypeError, match="needs a field"):
        Condition("eq", None, 1)(doc)
    with pytest.raises(TypeError, match="no callable"):
        Condition("predicate")(doc)
    with pytest.raises(ValueError, match="unknown Condition op"):
        Condition("bogus")(doc)

    assert Condition("predicate").describe() == "predicate"

    class Kind(Enum):
        A = "a"

    assert Condition.equals("kind", Kind.A).describe() == "kind == Kind.A"
    assert Condition.in_("kind", [Kind.A]).to_dict()["value"] == ["a"]
    assert Condition("predicate", fn=lambda a: True).describe() == "predicate"

    def named_pred(art):
        return True

    assert describe_condition(named_pred) == "named_pred"
    assert describe_condition(lambda a: True) == "lambda"
    assert describe_condition(42) == "int"
    assert describe_condition(None) == ""

    class BadDescribe:
        def describe(self):
            raise RuntimeError("no")

    assert describe_condition(BadDescribe()) == "BadDescribe"

    class GoodDescribe:
        def describe(self):
            return "good"

    assert describe_condition(GoodDescribe()) == "good"


def test_selector_construction_matching_collecting_and_lifecycle_helpers():
    with pytest.raises(ValueError, match="artifact_type"):
        Selector()
    ctx = Context()
    a = ctx.create(Doc(kind="note", status="ready"))
    b = ctx.create(Doc(kind="draft", status="new"))
    sel = Selector(Doc, condition=lambda art: art.data.kind == "note")
    assert sel.matches(a) and not sel.matches(b)
    assert [x.id for x in sel.collect(ctx)] == [a.id]
    assert Selector(Doc).collect(ctx) == [a, b]

    assert Selector.on_create(Doc).event_types == [EventType.ARTIFACT_CREATED]
    assert Selector.on_update(Doc).event_types == [EventType.ARTIFACT_UPDATED]
    assert Selector.on_stale(Doc).event_types == [EventType.ARTIFACT_STALE]
    assert Selector.by_field(Doc, "kind", "note").matches(a)
    assert Selector.by_status(Doc, "ready").matches(a)
    assert Selector.where(Doc, Condition.equals("kind", "note")).matches(a)
    assert Selector(Doc).on_create(Doc).event_types == [EventType.ARTIFACT_CREATED]

    custom = Selector(Other, include_subclasses=True, cross_turn=True)
    assert custom.include_subclasses and custom.cross_turn


def test_context_builders_ranking_exempt_reserve_and_truncation():
    counter = HeuristicTokenCounter()
    assert counter.count("") == 0
    assert counter.count("abcdefgh") >= 2
    ctx = Context()
    d1 = ctx.create(Doc(text="1" * 20))
    d2 = ctx.create(Doc(text="2" * 20))
    o1 = ctx.create(Other(text="other"))

    assert DefaultContextBuilder().build(ctx, None, [d1, d2]) == [d1, d2]

    ranked = TokenBudgetContextBuilder().build(ctx, None, [d1, d2])
    assert [a.id for a in ranked] == [d2.id, d1.id]
    ranked_custom = TokenBudgetContextBuilder(rank_key=lambda a: a.data.text).build(
        ctx, None, [d1, d2]
    )
    assert [a.id for a in ranked_custom] == [d2.id, d1.id]

    tight = TokenBudgetContextBuilder(max_tokens=1).build(ctx, None, [d1, d2])
    assert tight == [d2]

    exempt = TokenBudgetContextBuilder(max_tokens=1, exempt_types=(Other,)).build(
        ctx, None, [d1, o1]
    )
    assert {a.id for a in exempt} == {o1.id, d1.id}

    reserved = TokenBudgetContextBuilder(
        max_tokens=2,
        rank_key=lambda a: 0,
        token_counter=SimpleNamespace(count=lambda text: 2),
        min_keep={Other: 1},
    ).build(ctx, None, [d1, o1])
    assert o1 in reserved and d1 not in reserved

    seen: list[str] = []
    builder = TokenBudgetContextBuilder(
        max_tokens=100,
        render=lambda art: seen.append(art.id) or str(art.data.text),
    )
    builder.build(ctx, None, [d1])
    assert seen == [d1.id]

    all_kept = TokenBudgetContextBuilder(
        max_tokens=1, token_counter=SimpleNamespace(count=lambda text: 0)
    ).build(ctx, None, [d1, d2])
    assert len(all_kept) == 2


def test_missing_input_and_resource_errors_rendering_and_annotate():
    err = MissingInputError("answer", ["Answer"], ["Doc", "Other"], step_name="node")
    assert "in step 'node'" in str(err)
    assert "Available types: Doc, Other." in str(err)
    assert "No step in this runtime produces it" in str(err)
    err.annotate({"Answer": ["producer_b", "producer_a"]})
    assert "Produced by: Answer by producer_a, producer_b." in str(err)
    assert "Consume(T)" in str(err)
    many = [f"T{i}" for i in range(15)]
    err2 = MissingInputError("p", ["X"], many)
    assert "…" in str(err2)
    empty = MissingInputError("p", [], [], step_name="")
    assert "parameter 'p' expects any artifact" in str(empty)

    res = MissingResourceError("llm", object, step_name="node")
    assert "in step 'node'" in str(res)
    assert "not registered on RuntimeResources" in str(res)
    res2 = MissingResourceError("llm", str)
    assert "expects str" in str(res2)


class Seed(BaseModel):
    text: str = "seed"


class Mid(BaseModel):
    text: str = "mid"


class Final(BaseModel):
    text: str = "final"


async def _seed_to_mid(seed: Seed) -> Mid:
    return Mid(text=seed.text + "-mid")


async def _mid_to_final(mid: Mid) -> Final:
    return Final(text=mid.text + "-final")


def test_stage_and_schedule_validation_and_protocol():
    with pytest.raises(ValueError, match="non-empty"):
        Stage("", [object()])
    with pytest.raises(ValueError, match="wake"):
        Stage("s", [object()], wake="bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="at least one group"):
        Stage("s", [])
    unit = object()
    stage = Stage("s", [unit], reopen=True, wake="events")
    assert stage.groups == (unit,) and stage.reopen and stage.wake == "events"
    with pytest.raises(ValueError, match="at least one Stage"):
        StagedSchedule([])
    with pytest.raises(ValueError, match="unique"):
        StagedSchedule([Stage("s", [unit]), Stage("s", [unit])])
    schedule = StagedSchedule([stage])
    assert schedule.stages == (stage,)
    assert isinstance(ReactiveSchedule(), Schedule)


class LoopStart(BaseModel):
    text: str = "s"


async def _loop_tick(start: LoopStart) -> LoopStart:
    return LoopStart(text=start.text + "!")


class ReopenX(BaseModel):
    count: int = 0


class ReopenY(BaseModel):
    count: int = 0


class ReopenDone(BaseModel):
    count: int = 0


async def _reopen_first(x: ReopenX) -> ReopenY:
    return ReopenY(count=x.count + 1)


async def _reopen_second(y: ReopenY) -> ReopenX | ReopenDone:
    if y.count >= 2:
        return ReopenDone(count=y.count)
    return ReopenX(count=y.count)


def _single_group(name: str, fn) -> CompiledGroup:
    flow = Flow(name)
    node = flow.node(fn, name=name)
    flow.output(node)
    return flow.groups[0]


def test_run_generations_branches_stop_budget_and_iterations():
    ctx = Context()
    runtime = Runtime(ctx)
    runtime.request_stop()
    assert asyncio.run(run_generations(runtime, 5)) == 0
    assert runtime.outcome.value == "stopped"

    first = _single_group("first", _seed_to_mid)
    ctx2 = Context()
    ctx2.create(Seed(text="x"))
    runtime2 = Runtime(ctx2, groups=[first], budget=Budget(max_runs=0))
    assert asyncio.run(runtime2.arun()) == 0

    flow = Flow("limit")
    start = flow.input(LoopStart)
    node = flow.node(_loop_tick, inputs={"start": start}, name="tick")
    flow.output(node)
    ctx3 = Context()
    ctx3.create(LoopStart())
    runtime3 = Runtime(ctx3, groups=flow.groups)
    runtime3.run(max_iterations=2)
    assert runtime3.outcome.value == "iterations_exhausted"


def test_run_stages_wake_modes_reopen_tail_and_stop():
    first = _single_group("first", _seed_to_mid)
    second = _single_group("second", _mid_to_final)

    ctx = Context()
    ctx.create(Seed(text="hi"))
    schedule = StagedSchedule(
        [
            Stage("first", [first], wake="context"),
            Stage("second", [second], wake="turn"),
        ]
    )
    runtime = Runtime(ctx, groups=[first, second], turn_schedule=schedule)
    asyncio.run(runtime.arun())
    assert ctx.latest(Final).data.text == "hi-mid-final"

    ctx_events = Context()
    ctx_events.create(Seed(text="x"))
    runtime_events = Runtime(
        ctx_events,
        groups=[first],
        turn_schedule=StagedSchedule([Stage("first", [first], wake="events")]),
    )
    asyncio.run(runtime_events.arun())
    assert ctx_events.latest(Mid).data.text == "x-mid"

    reopen_a = _single_group("reopen-a", _reopen_first)
    reopen_b = _single_group("reopen-b", _reopen_second)
    ctx_reopen = Context()
    ctx_reopen.create(ReopenX(count=0))
    runtime_reopen = Runtime(
        ctx_reopen,
        groups=[reopen_a, reopen_b],
        turn_schedule=StagedSchedule(
            [Stage("a", [reopen_a], reopen=True), Stage("b", [reopen_b])]
        ),
    )
    asyncio.run(runtime_reopen.arun(max_iterations=12))
    assert ctx_reopen.latest(ReopenDone).data.count == 2

    ctx_tail = Context()
    ctx_tail.create(Seed(text="t"))
    other_tail = _single_group("tail", _seed_to_mid)
    runtime_tail = Runtime(
        ctx_tail,
        groups=[first, other_tail],
        turn_schedule=StagedSchedule([Stage("s", [first])]),
    )
    asyncio.run(runtime_tail.arun())
    assert ctx_tail.list_artifacts(Mid)

    ctx_tail2 = Context()
    ctx_tail2.create(Seed(text="t2"))
    runtime_tail2 = Runtime(
        ctx_tail2,
        groups=[first, other_tail],
        turn_schedule=StagedSchedule([Stage("extras", [first])]),
    )
    asyncio.run(runtime_tail2.arun())
    assert ctx_tail2.list_artifacts(Mid)

    ctx_stop = Context()
    ctx_stop.create(Seed(text="s"))
    runtime_stop = Runtime(ctx_stop, groups=[first])
    runtime_stop.request_stop()
    assert (
        asyncio.run(StagedSchedule([Stage("first", [first])]).run(runtime_stop, 5)) == 0
    )
    assert runtime_stop.outcome.value == "stopped"

    ctx_lim = Context()
    ctx_lim.create(Seed(text="l"))
    runtime_lim = Runtime(
        ctx_lim,
        groups=[first, second],
        turn_schedule=StagedSchedule(
            [Stage("first", [first]), Stage("second", [second])]
        ),
    )
    asyncio.run(runtime_lim.arun(max_iterations=1))
    assert runtime_lim.outcome.value in {"iterations_exhausted", "completed"}


def test_normalize_groups_all_forms_and_errors():
    flow = Flow("norm")
    q = flow.input(Seed)
    node = flow.node(_seed_to_mid, inputs={"seed": q}, name="node")
    flow.output(node)
    compiled = flow.pipeline.groups[0]

    assert normalize_groups(groups=[compiled]) == [compiled]
    assert [g.name for g in normalize_groups(groups=[flow])] == ["node"]
    assert [g.name for g in normalize_groups(groups=[flow.pipeline])] == ["node"]

    node_obj = CompiledNode(_seed_to_mid, name="raw")
    wrapped = normalize_groups(steps=[node_obj])
    assert wrapped and wrapped[0].name == "raw"
    wrapped_callable = normalize_groups(steps=[_seed_to_mid])
    assert wrapped_callable and wrapped_callable[0].name == "_seed_to_mid"

    with pytest.raises(TypeError, match="steps= accepts a Step/node"):
        normalize_groups(steps=[compiled])
    with pytest.raises(TypeError, match="steps= accepts one node"):
        normalize_groups(steps=[[node_obj]])
    with pytest.raises(TypeError, match="expects a compiled/callable"):
        normalize_groups(steps=[123])

    class WithAsUnits:
        def as_units(self):
            return [compiled]

    assert normalize_groups(groups=[WithAsUnits()]) == [compiled]

    class BadAsUnits:
        def as_units(self):
            return 1

    with pytest.raises(TypeError, match="must return a sequence"):
        normalize_groups(groups=[BadAsUnits()])

    class WithGroupsCallable:
        def groups(self):
            return [compiled]

    assert normalize_groups(groups=[WithGroupsCallable()]) == [compiled]
    with pytest.raises(TypeError, match="accepts a Group/runtime unit"):
        normalize_groups(groups=[object()])


async def _make_noop_node() -> Seed:
    return Seed()


def test_validate_report_helpers_and_contract_checks():
    report = ValidationReport()
    assert report.ok and report.render() == "reactifact validate: ok"
    assert report.raise_for_errors() is report
    report.issues.append(ValidationIssue("error", "e1", "bad", ("g",), "A"))
    report.issues.append(ValidationIssue("warning", "w1", "hmm"))
    assert not report.ok and report.errors[0].code == "e1"
    assert report.warnings[0].code == "w1"
    assert report.to_dict()["errors"] == 1
    assert "ERROR   e1: bad [g]" in report.render()
    assert '"warnings": 1' in report.to_json()
    bad = ValidationReport([ValidationIssue("error", "x", "y")])
    with pytest.raises(ValidationError, match="x"):
        bad.raise_for_errors()

    no_wake_node = CompiledNode(_make_noop_node, name="noop")
    no_wake_group = CompiledGroup(no_wake_node, consumes=[])
    rep = validate_contracts(groups=[no_wake_group], seeds=[Seed], terminal=[Mid])
    assert "never_scheduled" in {i.code for i in rep.issues}

    first = _single_group("first", _seed_to_mid)
    dup = validate_contracts(groups=[first, first])
    assert any(i.code == "duplicate_agent" for i in dup.issues)

    flow = Flow("bad")
    a = flow.input(Seed)
    node = flow.node(_seed_to_mid, inputs={"seed": a}, name="produce-mid")
    flow.output(node)
    groups = flow.groups
    unknown = validate_contracts(groups=groups, seeds=[], terminal=[])
    assert any(i.code == "unknown_input" for i in unknown.issues)
    assert any(i.code == "dead_output" for i in unknown.issues)

    async def cycle_node(doc: Doc) -> Other:
        return Other(text=doc.text)

    cyc_group = _single_group("cycle", cycle_node)
    rep_budget = validate_contracts(
        groups=[cyc_group],
        seeds=[Doc],
        terminal=[Other],
        budget=Budget(max_iterations=1),
    )
    assert not any(i.code == "cycle" for i in rep_budget.issues)
    rep_allow = validate_contracts(
        groups=[cyc_group], seeds=[Doc], terminal=[Other], allow_cycles=True
    )
    assert not any(i.code == "cycle" for i in rep_allow.issues)

    from reactifact.validate import _staged_issues

    r = ValidationReport()
    _staged_issues(
        r,
        [
            SimpleNamespace(name="late", groups=[first], reopen=False),
            SimpleNamespace(name="early", groups=[first], reopen=False),
        ],
        terminal=[Mid],
        agents=[first],
    )
    assert isinstance(r.issues, list)
