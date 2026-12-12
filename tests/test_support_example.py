"""The support/refund example: deterministic decision, HITL, nested operations."""

from __future__ import annotations

import asyncio
import json

from examples.support.models import Question, Reply
from examples.support.pipeline import build_app, build_chat
from reactifact import SessionStore
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.testing import ScenarioLab
from reactifact.tracing import TraceStore


def test_auto_refund_links_the_decision_and_policy():
    result = asyncio.run(
        ScenarioLab(build_app()).run(
            Question(
                text="My AeroPress arrived cracked. Order ORD-1042", order_id="ORD-1042"
            )
        )
    )

    reply = result.artifacts(Reply).exists()
    assert reply.approved is True
    assert reply.order_id == "ORD-1042"
    assert reply.amount == 89.0
    assert reply.citations == ["policy.md"]
    assert result.relations.has(relation="supported_by")
    assert result.operations.called("knowledge.query")
    assert result.operations.with_attr("source_id", "policy")
    assert result.path.all().count("decide") == 1
    assert result.trace is not None
    assert any(
        tool.tool == "fetch_order" and tool.ok
        for span in result.trace.spans
        for tool in span.tools
    )
    result.events.contains("Looking up the order")
    result.events.contains("Searching the refund policy")
    result.errors.none()


def test_outside_window_is_denied_without_an_approval():
    result = asyncio.run(
        ScenarioLab(build_app()).run(
            Question(text="I want to return ORD-3301", order_id="ORD-3301")
        )
    )

    reply = result.artifacts(Reply).exists()
    assert reply.approved is False
    assert reply.needs_approval is False
    assert "outside the 30-day" in reply.text
    result.errors.none()


def test_over_limit_refund_waits_for_a_manager_and_resumes(tmp_path):
    chat = build_chat(
        store=SessionStore(InMemoryKVBackend()),
        trace_store=TraceStore(str(tmp_path / "traces.db")),
    )

    first = asyncio.run(chat.invoke("I'd like a refund for ORD-2087", session_id="s1"))
    assert first["waiting"] is True
    assert first["order_id"] == "ORD-2087"
    assert "manager" in first["reply"].lower()

    second = asyncio.run(chat.invoke("yes, approve it", session_id="s1"))
    assert second["waiting"] is False
    assert second["approved"] is True
    assert second["escalated"] is True
    assert second["amount"] == 349.0


def test_unknown_order_is_an_honest_terminal_reply():
    result = asyncio.run(
        ScenarioLab(build_app()).run(
            Question(text="Please refund ORD-9999", order_id="ORD-9999")
        )
    )

    reply = result.artifacts(Reply).exists()
    assert "couldn't find order ORD-9999" in reply.text
    result.errors.none()


class EchoLLM:
    """A tiny provider that proves `build_app(llm=...)` is really injected."""

    model = "echo"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        body = json.dumps({"text": "Polished: " + request.messages[-1].content})
        return LLMResponse(text=body)

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text="Polished")


def test_a_custom_llm_can_phrase_the_reply_without_owning_the_facts():
    result = asyncio.run(
        ScenarioLab(build_app(llm=EchoLLM())).run(
            Question(text="refund ORD-1042", order_id="ORD-1042")
        )
    )

    reply = result.artifacts(Reply).exists()
    assert reply.text.startswith("Polished:")
    assert "ORD-1042" in reply.text
    assert "$89.00" in reply.text
    assert result.llm.calls == 1
