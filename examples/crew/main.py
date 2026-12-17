"""A small CrewAI-style support crew ported to typed reactifact Flow nodes.

Run offline: ``.venv/bin/python -m examples.crew.main``.
"""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Application, Flow, LLMProvider, RuntimeResources
from reactifact.structured import llm_reply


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
    text = ticket.text.lower()
    if "refund" in text:
        return PolicyCheck(topic="refund", covered=True)
    return PolicyCheck(topic="other", covered=False)


async def decide(check: PolicyCheck) -> Decision:
    if check.covered:
        return Decision(verdict="approve", reason="refund policy covers this request")
    return Decision(verdict="escalate", reason="needs a human review")


async def draft_reply(
    decision: Decision,
    ticket: Ticket,
    llm: LLMProvider | None,
) -> Reply:
    text = await llm_reply(
        llm,
        system="You are a concise support agent. Explain the decision politely.",
        user=f"Ticket: {ticket.text}\nDecision: {decision.verdict} — {decision.reason}",
    )
    verdict = decision.verdict
    reason = decision.reason
    return Reply(text=text or f"Decision: {verdict}. Reason: {reason}.")


FLOW = Flow(name="support-crew")
ticket = FLOW.input(Ticket)
check = FLOW.node(check_policy, inputs={"ticket": ticket}, name="check_policy")
decision = FLOW.node(decide, inputs={"check": check}, name="decide")
reply = FLOW.node(
    draft_reply,
    inputs={"decision": decision, "ticket": ticket.readonly()},
    name="draft_reply",
)
FLOW.output(reply)


def build_app(resources: RuntimeResources | None = None) -> Application:
    return FLOW.compile(resources=resources or RuntimeResources.from_env())


def main() -> None:
    result = build_app().run(Ticket(text="I need a refund for order 42"))
    decision = result.latest(Decision)
    reply = result.latest(Reply)
    assert decision is not None and reply is not None
    print(f"decision: {decision.data.verdict} ({decision.data.reason})")
    print(f"reply: {reply.data.text}")


if __name__ == "__main__":
    main()
