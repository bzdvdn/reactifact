"""The clean node-first Flow API: typed callables, linked provenance, one compile.

Run offline: ``.venv/bin/python -m examples.flow_quickstart``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel
from reactifact import SUPPORTED_BY, Artifact, Flow, Linked, RuntimeResources


class Ticket(BaseModel):
    text: str


class PolicyCheck(BaseModel):
    topic: str
    covered: bool


class Decision(BaseModel):
    verdict: str


class Reply(BaseModel):
    text: str


def check_policy(ticket: Ticket) -> PolicyCheck:
    covered = "refund" in ticket.text.lower()
    return PolicyCheck(topic="refund" if covered else "other", covered=covered)


def decide(check: PolicyCheck) -> Decision:
    return Decision(verdict="approve" if check.covered else "escalate")


def draft_reply(
    decision: Annotated[Artifact[Decision], SUPPORTED_BY],
    ticket: Ticket,
) -> Linked[Reply]:
    return Linked(
        Reply(text=f"{decision.data.verdict}: {ticket.text}"),
        links=[(SUPPORTED_BY, decision)],
    )


flow = Flow(name="support")
ticket = flow.input(Ticket)
draft_node = flow.node(
    draft_reply,
    inputs={"ticket": ticket.readonly()},
    name="draft_reply",
)
# `flow.chain` auto-binds each step's typed input to the previous output;
# the pre-mounted reply node keeps its extra read-only `ticket` input.
reply = flow.chain(ticket, check_policy, decide, draft_node)
flow.output(reply)


def main() -> None:
    app = flow.compile(resources=RuntimeResources())
    result = app.run(Ticket(text="I need a refund for order 42"))
    reply = result.latest(Reply)
    assert reply is not None
    print(reply.data.text)
    print(
        "supported_by:", [a.id for a in result.context.related(reply.id, SUPPORTED_BY)]
    )


if __name__ == "__main__":
    main()
