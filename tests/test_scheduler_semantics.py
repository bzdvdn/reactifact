"""Pins for the documented scheduler semantics (`docs/en/scheduler-semantics.md`).

Focused on the claims that previously had no dedicated home after the legacy
scheduler tests were removed: generation snapshots, stage quiescence and
budget slicing.
"""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Budget, Flow, RunOutcome, RuntimeResources
from reactifact.replay import counter_ids


class Question(BaseModel):
    text: str


class A(BaseModel):
    text: str


class B(BaseModel):
    text: str


class C(BaseModel):
    text: str


class End(BaseModel):
    text: str


def _a(q: Question) -> A:
    return A(text=f"a:{q.text}")


def _b(a: A) -> B:
    return B(text=f"b:{a.text}")


def _c(q: Question) -> C:
    return C(text=f"c:{q.text}")


def _end(b: B) -> End:
    return End(text=f"end:{b.text}")


def _first_seen(result) -> list[str]:
    return list(dict.fromkeys(c.author for c in result.context.history()))


def _resources() -> RuntimeResources:
    return RuntimeResources(id_factory=counter_ids())


def test_generation_snapshot_defers_consumer_of_same_generation_write() -> None:
    flow = Flow("snapshot")
    question = flow.input(Question)
    flow.node(_a, inputs={"q": question}, name="a", priority=1)
    flow.node(_c, inputs={"q": question}, name="c", priority=2)
    flow.node(_b, name="b")
    end = flow.node(_end, name="end")
    flow.output(end)

    result = flow.run(Question(text="seed"), resources=_resources())

    # `b` consumes `a`, which is created in the same generation as `c`; the
    # snapshot hides `a` from `b` until the next generation.
    assert _first_seen(result) == ["a", "c", "b", "end"]
    assert result.outcome is RunOutcome.COMPLETED


def test_stage_runs_to_quiescence_before_the_next_stage() -> None:
    flow = Flow("stage-quiescence")
    question = flow.input(Question)
    with flow.stage("grow") as grow:
        grow.node(_a, inputs={"q": question}, name="a")
        grow.node(_b, name="b")
    with flow.stage("finish") as finish:
        end = finish.node(_end, name="end")
    flow.output(end)

    result = flow.run(Question(text="seed"), resources=_resources())

    # `a` and `b` chain inside one stage across two generations; `end` waits
    # for the stage barrier even though its `B` input existed before it.
    assert _first_seen(result) == ["a", "b", "end"]
    assert result.outcome is RunOutcome.COMPLETED


def test_budget_slice_runs_by_priority_and_reports_exceeded() -> None:
    flow = Flow("budget-slice")
    question = flow.input(Question)
    flow.node(_a, inputs={"q": question}, name="a", priority=1)
    c = flow.node(_c, inputs={"q": question}, name="c", priority=2)
    flow.output(c)

    result = flow.run(
        Question(text="seed"),
        budget=Budget(max_runs=1),
        resources=_resources(),
    )

    assert result.outcome is RunOutcome.BUDGET_RUNS_EXCEEDED
    assert result.runs == 1
    assert _first_seen(result) == ["a"]
    assert result.context.latest(C) is None
