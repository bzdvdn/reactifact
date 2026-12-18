"""`add_keyed_cleanup`: delete scratch artifacts addressed by `ArtifactKey` ids."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import ArtifactKey, Context, Flow
from reactifact.contracts import describe_contracts
from reactifact.recipes import add_cleanup_plan, add_keyed_cleanup


class Final(BaseModel):
    query_id: str
    text: str


class Scratch(BaseModel):
    query_id: str
    text: str


AnswerKey = ArtifactKey(Final, prefix="final", field="query_id")
ScratchKey = ArtifactKey(Scratch, prefix="scratch", field="query_id")


def _run(builder) -> Context:
    context = Context()
    context.create(Scratch(query_id="q1", text="scratch q1"), id=ScratchKey("q1"))
    context.create(Scratch(query_id="q2", text="scratch q2"), id=ScratchKey("q2"))
    context.create(Final(query_id="q1", text="final q1"), id=AnswerKey("q1"))
    flow = Flow("keyed-cleanup")
    terminal = flow.input(Final)
    builder(flow, terminal)
    asyncio.run(flow.compile(validate=False).runtime(context).arun())
    return context


def test_keyed_cleanup_deletes_only_the_terminal_turn():
    context = _run(
        lambda flow, source: add_keyed_cleanup(
            flow,
            source=source,
            scratch_keys=[ScratchKey],
        )
    )
    assert context.get(ScratchKey("q1")) is None
    assert context.get(ScratchKey("q2")) is not None


def test_keyed_cleanup_supports_singleton_scratch_keys():
    from reactifact.artifacts import ArtifactKey as Key

    class Note(BaseModel):
        text: str

    note_key = Key(Note, prefix="note")
    context = Context()
    context.create(Final(query_id="q1", text="final"), id=AnswerKey("q1"))
    context.create(Note(text="scratch"), id="note")
    flow = Flow("keyed-cleanup")
    terminal = flow.input(Final)
    add_keyed_cleanup(flow, source=terminal, scratch_keys=[note_key])
    asyncio.run(flow.compile(validate=False).runtime(context).arun())
    assert context.get("note") is None


def test_keyed_cleanup_contract_is_honest():
    flow = Flow("cleanup")
    source = flow.input(Final)
    add_keyed_cleanup(flow, source=source, scratch_keys=[ScratchKey])
    report = describe_contracts(flow.groups).to_dict()
    step = report["agents"][0]["steps"][0]
    assert "Scratch" in step["deletes"]


def test_keyed_cleanup_requires_scratch_keys():
    flow = Flow("cleanup")
    source = flow.input(Final)
    with pytest.raises(ValueError, match="scratch key"):
        add_keyed_cleanup(flow, source=source, scratch_keys=[])


def test_cleanup_plan_combines_scoped_and_keyed_scratch():
    class Loose(BaseModel):
        query_id: str
        text: str

    context = Context()
    context.create(Scratch(query_id="q1", text="keyed q1"), id=ScratchKey("q1"))
    context.create(Scratch(query_id="q2", text="keyed q2"), id=ScratchKey("q2"))
    context.create(Loose(query_id="q1", text="loose q1"))
    context.create(Loose(query_id="q2", text="loose q2"))
    context.create(Final(query_id="q1", text="final q1"), id=AnswerKey("q1"))
    flow = Flow("cleanup-plan")
    terminal = flow.input(Final)
    add_cleanup_plan(
        flow,
        source=terminal,
        scoped=(Loose,),
        keyed=(ScratchKey,),
        scope="query_id",
    )
    asyncio.run(flow.compile(validate=False).runtime(context).arun())

    assert context.get(ScratchKey("q1")) is None
    assert context.get(ScratchKey("q2")) is not None
    assert [a.data.query_id for a in context.list_artifacts(Loose)] == ["q2"]
