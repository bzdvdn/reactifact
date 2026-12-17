"""Typed-port Flow wired from plain callables with explicit ports.

Run offline: ``.venv/bin/python -m examples.node_flow``.

Nodes are plain typed callables: inputs are bound to typed ports, outputs from
the return annotation. Returning an ``Artifact(data, id=...)`` sets the id
explicitly (and refreshes that id if it already exists). Provenance is derived
from inputs — ``derived_from`` by default, or a relation constant placed in
``Annotated[...]`` such as ``SUPPORTED_BY``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel
from reactifact import DERIVED_FROM, SUPPORTED_BY, Artifact, Flow


class Ticket(BaseModel):
    text: str


class PolicyCheck(BaseModel):
    topic: str
    covered: bool


class Decision(BaseModel):
    verdict: str
    reason: str


class Reply(BaseModel):
    text: str


def check_policy(ticket: Ticket) -> PolicyCheck:
    covered = "refund" in ticket.text.lower()
    return PolicyCheck(topic="refund" if covered else "other", covered=covered)


def decide(check: PolicyCheck) -> Decision:
    if check.covered:
        return Decision(verdict="approve", reason="refund policy covers it")
    return Decision(verdict="escalate", reason="needs a human check")


def draft_reply(
    decision: Annotated[Decision, SUPPORTED_BY],
    ticket: Artifact[Ticket],
) -> Artifact[Reply]:
    return Artifact(
        Reply(text=f"{decision.verdict}: {ticket.data.text}"),
        id=f"reply:{ticket.id}",
    )


pipeline = Flow(name="support")
ticket = pipeline.input(Ticket)
check = pipeline.node(check_policy, inputs={"ticket": ticket}, name="check_policy")
decision = pipeline.node(decide, inputs={"check": check}, name="decide")
reply = pipeline.node(
    draft_reply,
    inputs={"decision": decision, "ticket": ticket},
    name="draft_reply",
)
pipeline.output(reply)


def main() -> None:
    result = pipeline.compile().run(Ticket(text="I need a refund for order 42"))
    reply = result.latest(Reply)
    assert reply is not None
    print(f"{reply.id}: {reply.data.text}")
    print(
        "supported_by:",
        sorted(
            item.data_type.rsplit(".", 1)[-1]
            for item in result.context.related(reply.id, SUPPORTED_BY)
        ),
    )
    print(
        "derived_from:",
        sorted(
            item.data_type.rsplit(".", 1)[-1]
            for item in result.context.related(reply.id, DERIVED_FROM)
        ),
    )


if __name__ == "__main__":
    main()
