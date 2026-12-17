"""Typed inputs, non-waking reads and debounced fan-out."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel
from reactifact import Artifact, Budget, Context
from reactifact._step import Latest, Select
from reactifact.flow._reactive import Flow
from reactifact.flow.nodes import BaseNode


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


async def fan_out_facts(topic: Topic) -> list[Artifact[Fact]]:
    return [
        Artifact(Fact(topic=topic.name, text="typed inputs"), id="fact:1"),
        Artifact(Fact(topic=topic.name, text="debounced fan-out"), id="fact:2"),
        Artifact(Fact(topic=topic.name, text="scoped history"), id="fact:3"),
    ]


async def collect_facts(
    facts: list[Artifact[Fact]],
    policy: Policy,
    topic: Annotated[Topic, Latest()],
) -> Artifact[Digest]:
    return Artifact(
        Digest(
            topic=topic.name,
            facts=[fact.data.text for fact in facts],
            max_facts=policy.max_facts,
        ),
        id="digest:1",
    )


_FAN_OUT = BaseNode.from_callable(fan_out_facts, provenance=None)
_COLLECT = BaseNode.from_callable(collect_facts, provenance=None)

FLOW = Flow(name="reactive")
FLOW.node_group(
    [_FAN_OUT, _COLLECT],
    on=[Topic, Select[Fact].latest().debounce()],
    name="reactive",
)
FLOW.start(_FAN_OUT).finish(_COLLECT)


async def run_reactive() -> dict[str, Any]:
    context = Context()
    context.create(Topic(name="durability"), id="topic:1")
    context.create(Policy(max_facts=3), id="policy:1")
    app = FLOW.compile(budget=Budget(max_runs=20), validate=False)
    await app.runtime(context).arun()

    digest = context.latest(Digest)
    assert digest is not None
    return {
        "digest_count": len(context.list_artifacts(Digest)),
        "facts": digest.data.facts,
        "topic": digest.data.topic,
        "max_facts": digest.data.max_facts,
    }
