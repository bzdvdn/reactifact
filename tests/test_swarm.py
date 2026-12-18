"""Swarm recipe: peer handoffs, provenance, cycle and hop guards."""

from __future__ import annotations

import asyncio
import inspect

import pytest
from pydantic import BaseModel
from reactifact import Artifact, Context, Flow
from reactifact.recipes.swarm import (
    Handoff,
    SwarmCycle,
    SwarmError,
    SwarmLimit,
    swarm,
)


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Note(BaseModel):
    text: str


async def triage(question: Question) -> Artifact[Handoff]:
    return Artifact(
        Handoff(to="billing", reason="refund", payload={"text": question.text}),
        id="handoff:triage",
    )


async def billing(handoff: Handoff) -> Answer:
    return Answer(text=f"billing: {handoff.payload['text']}")


def _flow(name: str, input_type: type[BaseModel], fn) -> Flow:
    flow = Flow(name=name)
    source = flow.input(input_type)
    params = list(inspect.signature(fn).parameters)
    bindings = {params[0]: source} if params else {}
    out = flow.node(fn, inputs=bindings, name=name, provenance=None)
    flow.output(out)
    return flow


def _agent(name: str, fn, input_type: type[BaseModel] = Question) -> Flow:
    return _flow(name, input_type, fn)


def test_swarm_hands_off_and_records_provenance():
    async def go():
        return await swarm(
            Context(),
            agents={
                "triage": _agent("triage", triage),
                "billing": _agent("billing", billing, Handoff),
            },
            start="triage",
            input=Question(text="refund"),
            final_type=Answer,
            max_hops=4,
        )

    result = asyncio.run(go())

    assert result.final is not None
    assert result.final.data.text == "billing: refund"
    assert len(result.handoffs) == 1
    handoff = result.handoffs[0].data
    assert handoff.from_agent == "triage"
    assert handoff.to == "billing"
    assert handoff.hop == 1
    assert len(result.run_ids) == 2
    assert len(result.context.relations()) == 2  # handoff_from + derived_from


async def loop_a(_data: Handoff) -> Handoff:
    return Handoff(to="b", reason="again")


async def loop_b(_data: Handoff) -> Handoff:
    return Handoff(to="a", reason="back")


def test_swarm_rejects_a_cycle_by_default():
    async def go():
        await swarm(
            Context(),
            agents={
                "a": _agent("a", loop_a, Handoff),
                "b": _agent("b", loop_b, Handoff),
            },
            start="a",
            input=Handoff(to="b"),
            max_hops=10,
        )

    with pytest.raises(SwarmCycle, match="revisit"):
        asyncio.run(go())


def test_swarm_honours_max_hops_when_repeats_allowed():
    async def go():
        await swarm(
            Context(),
            agents={
                "a": _agent("a", loop_a, Handoff),
                "b": _agent("b", loop_b, Handoff),
            },
            start="a",
            input=Handoff(to="b"),
            max_hops=2,
            allow_repeat=True,
        )

    with pytest.raises(SwarmLimit, match="max_hops=2"):
        asyncio.run(go())


def test_swarm_rejects_unknown_target():
    async def missing(_data: Question) -> Handoff:
        return Handoff(to="missing")

    async def go():
        await swarm(
            Context(),
            agents={"a": _agent("a", missing)},
            start="a",
            input=Question(text="x"),
        )

    with pytest.raises(SwarmError, match="missing"):
        asyncio.run(go())


def test_swarm_requires_a_final_output():
    async def note(_data: Question) -> Note:
        return Note(text="not final")

    async def go():
        await swarm(
            Context(),
            agents={"a": _agent("a", note)},
            start="a",
            input=Question(text="x"),
            final_type=Answer,
        )

    with pytest.raises(SwarmError, match="Answer"):
        asyncio.run(go())
