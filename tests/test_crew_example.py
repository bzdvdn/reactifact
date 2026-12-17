"""The CrewAI-style example runs offline and keeps the decision deterministic."""

from __future__ import annotations

from examples.crew.main import FLOW, Decision, Reply, Ticket, build_app
from reactifact import RuntimeResources


def test_crew_example_offline_policy_and_reply():
    app = build_app(RuntimeResources())
    result = app.run(Ticket(text="I need a refund for order 42"))
    decision = result.latest(Decision)
    reply = result.latest(Reply)
    assert decision is not None
    assert decision.data.verdict == "approve"
    assert reply is not None
    assert "approve" in reply.data.text
    assert result.context.related(reply.id, "derived_from")


def test_crew_example_flow_wiring():
    assert FLOW.seed_type is Ticket
    assert FLOW.answer_type is Reply
    assert [group.name for group in FLOW.pipeline.groups] == [
        "check_policy",
        "decide",
        "draft_reply",
    ]
