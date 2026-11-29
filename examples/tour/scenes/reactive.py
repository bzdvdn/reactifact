"""Typed inputs, non-waking reads and debounced fan-out."""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel
from reactifact import (
    Agent,
    Artifact,
    Binding,
    Budget,
    Consume,
    Context,
    Emit,
    Latest,
    Read,
    Step,
)
from reactifact.runtime import Runtime


class Topic(BaseModel):
    name: str


class Policy(BaseModel):
    max_facts: int


class Fact(BaseModel):
    topic: str
    text: str


class Digest(BaseModel):
    topic: str
    facts: list[str]
    max_facts: int


class FanOutFacts(Step):
    reads = (Topic,)
    produces = (Fact,)

    async def run(self, topic: Topic) -> list[Emit]:
        return [
            Emit(Fact(topic=topic.name, text="typed inputs"), id="fact:1"),
            Emit(Fact(topic=topic.name, text="debounced fan-out"), id="fact:2"),
            Emit(Fact(topic=topic.name, text="scoped history"), id="fact:3"),
        ]


class CollectFacts(Step):
    reads = (Read(Fact),)
    produces = (Digest,)

    async def run(
        self,
        facts: list[Artifact[Fact]],
        policy: Policy,
        topic: Latest[Topic],
    ) -> Emit:
        return Emit(
            Digest(
                topic=cast(Topic, topic).name,
                facts=[fact.data.text for fact in facts],
                max_facts=policy.max_facts,
            ),
            id="digest:1",
        )


async def run_reactive() -> dict[str, Any]:
    context = Context()
    context.create(Topic(name="durability"), id="topic:1")
    context.create(Policy(max_facts=3), id="policy:1")
    runtime = Runtime(
        context,
        agents=[
            Binding(
                Agent(
                    "reactive",
                    steps=[FanOutFacts(), CollectFacts()],
                ),
                consumes=[Consume(Topic), Consume(Fact, debounce=True)],
            )
        ],
        budget=Budget(max_runs=20),
    )
    await runtime.arun()

    digest = context.latest(Digest)
    assert digest is not None
    return {
        "digest_count": len(context.list_artifacts(Digest)),
        "facts": digest.data.facts,
        "topic": digest.data.topic,
        "max_facts": digest.data.max_facts,
    }
