"""`KeyedCleanup`: delete scratch artifacts addressed by `ArtifactKey` ids."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import ArtifactKey, Context
from reactifact.binding import Binding
from reactifact.contracts import describe_contracts
from reactifact.recipes.cleanup import KeyedCleanup
from reactifact.runtime import Runtime


class Final(BaseModel):
    query_id: str
    text: str


class Scratch(BaseModel):
    query_id: str
    text: str


AnswerKey = ArtifactKey(Final, prefix="final", field="query_id")
ScratchKey = ArtifactKey(Scratch, prefix="scratch", field="query_id")


def test_keyed_cleanup_deletes_only_the_terminal_turn():
    context = Context()
    context.create(Scratch(query_id="q1", text="scratch q1"), id=ScratchKey("q1"))
    context.create(Scratch(query_id="q2", text="scratch q2"), id=ScratchKey("q2"))
    context.create(Final(query_id="q1", text="final q1"), id=AnswerKey("q1"))

    cleanup = KeyedCleanup(AnswerKey, scratch_keys=[ScratchKey])
    asyncio.run(Runtime(context, steps=[cleanup]).arun())

    assert context.get(ScratchKey("q1")) is None
    assert context.get(ScratchKey("q2")) is not None


def test_keyed_cleanup_supports_singleton_scratch_keys():
    class Note(BaseModel):
        text: str

    note_key = ArtifactKey(Note, prefix="note")
    context = Context()
    context.create(Final(query_id="q1", text="final"), id=AnswerKey("q1"))
    context.create(Note(text="scratch"), id="note")

    cleanup = KeyedCleanup(AnswerKey, scratch_keys=[note_key])
    asyncio.run(Runtime(context, steps=[cleanup]).arun())

    assert context.get("note") is None


def test_keyed_cleanup_contract_is_honest():
    cleanup = KeyedCleanup(AnswerKey, scratch_keys=[ScratchKey])
    report = describe_contracts([Binding(steps=[cleanup])]).to_dict()
    step = report["agents"][0]["steps"][0]

    assert step["produces"] == []
    assert step["deletes"] == ["Scratch"]


def test_keyed_cleanup_requires_scratch_keys():
    with pytest.raises(ValueError, match="scratch key"):
        KeyedCleanup(AnswerKey, scratch_keys=[])


def test_cleanup_plan_combines_scoped_and_keyed_scratch():
    from reactifact.recipes.cleanup import CleanupPlan

    class Loose(BaseModel):
        query_id: str
        text: str

    context = Context()
    context.create(Scratch(query_id="q1", text="keyed q1"), id=ScratchKey("q1"))
    context.create(Scratch(query_id="q2", text="keyed q2"), id=ScratchKey("q2"))
    context.create(Loose(query_id="q1", text="loose q1"))
    context.create(Loose(query_id="q2", text="loose q2"))
    context.create(Final(query_id="q1", text="final q1"), id=AnswerKey("q1"))

    cleanup = CleanupPlan(
        AnswerKey,
        scoped=(Loose,),
        keyed=(ScratchKey,),
        scope="query_id",
    )
    asyncio.run(Runtime(context, steps=[cleanup]).arun())

    assert context.get(ScratchKey("q1")) is None
    assert context.get(ScratchKey("q2")) is not None
    assert [a.data.query_id for a in context.list_artifacts(Loose)] == ["q2"]
