"""Swarm: a peer-to-peer handoff with provenance and a hop limit."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Context, Flow
from reactifact.recipes.swarm import Handoff, swarm


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def triage(question: Question) -> Artifact[Handoff]:
    return Artifact(
        Handoff(
            to="billing",
            reason="refund request",
            payload={"text": question.text},
        ),
        id="handoff:triage",
    )


async def billing(handoff: Handoff) -> Answer:
    return Answer(text=f"billing handled: {handoff.payload['text']}")


TRIAGE_FLOW = Flow(name="triage")
_triage_question = TRIAGE_FLOW.input(Question)
TRIAGE_FLOW.output(
    TRIAGE_FLOW.node(
        triage,
        inputs={"question": _triage_question},
        name="triage",
        provenance=None,
    )
)
BILLING_FLOW = Flow(name="billing")
_billing_handoff = BILLING_FLOW.input(Handoff)
BILLING_FLOW.output(
    BILLING_FLOW.node(
        billing,
        inputs={"handoff": _billing_handoff},
        name="billing",
        provenance=None,
    )
)


async def run_swarm_scene() -> dict[str, Any]:
    result = await swarm(
        Context(),
        agents={
            "triage": TRIAGE_FLOW,
            "billing": BILLING_FLOW,
        },
        start="triage",
        input=Question(text="refund please"),
        final_type=Answer,
        max_hops=4,
    )
    handoff = result.handoffs[0].data if result.handoffs else None
    return {
        "final": result.final.data.text if result.final is not None else None,
        "hops": len(result.handoffs),
        "from": handoff.from_agent if handoff is not None else None,
        "to": handoff.to if handoff is not None else None,
        "run_ids": len(result.run_ids),
        "relations": len(result.context.relations()),
    }
