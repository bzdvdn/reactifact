"""Deterministic typed-Flow runs: same flow, seed and ids give the same state.

`context_hash` is state-only (timestamps excluded), and commit order follows
priority/stage rules — this module pins both for the reactive and staged
schedules that replaced the removed legacy scheduler tests.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Flow, RuntimeResources
from reactifact.audit import context_hash
from reactifact.replay import counter_ids, verify_run


class Question(BaseModel):
    text: str


class A(BaseModel):
    text: str


class B(BaseModel):
    text: str


class End(BaseModel):
    text: str


def _a(q: Question) -> A:
    return A(text=f"a:{q.text}")


def _b(q: Question) -> B:
    return B(text=f"b:{q.text}")


def _end(a: A, b: B) -> End:
    return End(text=f"{a.text}+{b.text}")


def _b_from_a(a: A) -> B:
    return B(text=f"b:{a.text}")


def _end_from_b(b: B) -> End:
    return End(text=f"end:{b.text}")


def _reactive_flow(
    order: tuple[str, str] = ("a", "b"),
    priorities: dict[str, int] | None = None,
) -> Flow:
    flow = Flow("reactive-determinism")
    question = flow.input(Question)
    for name in order:
        fn = _a if name == "a" else _b
        flow.node(
            fn,
            inputs={"q": question},
            name=name,
            priority=None if priorities is None else priorities[name],
        )
    end = flow.node(_end, name="end")
    flow.output(end)
    return flow


def _staged_flow() -> Flow:
    flow = Flow("staged-determinism")
    question = flow.input(Question)
    with flow.stage("first") as first:
        first.node(_a, inputs={"q": question}, name="a")
    with flow.stage("second") as second:
        second.node(_b_from_a, name="b")
        end = second.node(_end_from_b, name="end")
    flow.output(end)
    return flow


def _run(flow: Flow):
    return flow.run(
        Question(text="seed"),
        resources=RuntimeResources(id_factory=counter_ids()),
    )


def _authors(result) -> list[str]:
    return [commit.author for commit in result.context.history()]


def _first_seen(result) -> list[str]:
    return list(dict.fromkeys(_authors(result)))


def test_reactive_flow_is_reproducible_run_to_run() -> None:
    flow = _reactive_flow()
    first = _run(flow)
    second = _run(flow)

    assert context_hash(first.context) == context_hash(second.context)
    assert _authors(first) == _authors(second)
    assert _first_seen(first) == ["a", "b", "end"]


def test_staged_flow_is_reproducible_run_to_run() -> None:
    flow = _staged_flow()
    first = _run(flow)
    second = _run(flow)

    assert context_hash(first.context) == context_hash(second.context)
    assert _authors(first) == _authors(second)
    assert _first_seen(first) == ["a", "b", "end"]


def test_priority_orders_commits_independently_of_registration_order() -> None:
    priorities = {"a": 5, "b": 1}
    a_then_b = _first_seen(_run(_reactive_flow(("a", "b"), priorities)))
    b_then_a = _first_seen(_run(_reactive_flow(("b", "a"), priorities)))

    assert a_then_b == ["b", "a", "end"]
    assert b_then_a == ["b", "a", "end"]


def test_equal_priority_keeps_registration_order() -> None:
    assert _first_seen(_run(_reactive_flow(("a", "b")))) == ["a", "b", "end"]
    assert _first_seen(_run(_reactive_flow(("b", "a")))) == ["b", "a", "end"]


def test_verify_run_certifies_repeated_staged_runs() -> None:
    async def build(resources: RuntimeResources):
        app = _staged_flow().compile(resources=resources)
        result = await app.arun(Question(text="seed"))
        return result.context

    report = asyncio.run(verify_run(build))
    assert report.ok is True
    assert report.repeat == 2
    assert len(set(report.hashes)) == 1
