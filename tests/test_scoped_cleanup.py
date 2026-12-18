"""`add_scoped_cleanup`: delete a turn's scratch by scope, not by id."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Context, Flow
from reactifact.contracts import describe_contracts
from reactifact.recipes import add_scoped_cleanup


class Question(BaseModel):
    query_id: str
    text: str


class Scratch(BaseModel):
    query_id: str
    text: str


class Final(BaseModel):
    query_id: str
    text: str


def _run(cleanup_builder) -> Context:
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Scratch(query_id="q1", text="scratch q1"))
    context.create(Scratch(query_id="q2", text="scratch q2"))
    context.create(Final(query_id="q1", text="final q1"))
    flow = Flow("scoped-cleanup")
    final_port = flow.input(Final)
    cleanup_builder(flow, final_port)
    asyncio.run(flow.compile(validate=False).runtime(context).arun())
    return context


def test_scoped_cleanup_deletes_only_the_terminal_turn():
    context = _run(
        lambda flow, source: add_scoped_cleanup(
            flow,
            source=source,
            scratch_types=(Scratch,),
            scope="query_id",
        )
    )
    scratches = {a.data.query_id for a in context.list_artifacts(Scratch)}
    assert scratches == {"q2"}


def test_scoped_cleanup_contract_is_honest():
    flow = Flow("cleanup")
    source = flow.input(Final)
    add_scoped_cleanup(
        flow,
        source=source,
        scratch_types=(Scratch,),
        scope="query_id",
    )
    report = describe_contracts(flow.groups).to_dict()
    step = report["agents"][0]["steps"][0]
    assert "Scratch" in step["deletes"]


def test_scoped_cleanup_requires_scratch_types():
    flow = Flow("cleanup")
    source = flow.input(Final)
    try:
        add_scoped_cleanup(flow, source=source, scratch_types=(), scope="query_id")
    except ValueError as exc:
        assert "scratch type" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")
