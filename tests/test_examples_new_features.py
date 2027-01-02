"""Focused demo coverage for 0.47 features in existing examples."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from reactifact import PendingQuestion
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)


class ScriptedLLM(LLMProvider):
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        yield LLMResponseChunk(text="")


def _answers_for(ctx: Any, query_id: str) -> list[Any]:
    from examples.devops.models import ChatReply

    return [r for r in ctx.list_artifacts(ChatReply) if r.data.query_id == query_id]


def test_devops_tool_policy_marks_approval_on_hitl_restart(
    tmp_path: Path,
) -> None:
    # admin1: destructive kubectl_restart asks approval with policy metadata.
    from examples.devops.agents import FLOW
    from examples.devops.models import UserMsg
    from examples.devops.resources import build_resources
    from examples.devops.tools import CALLS
    from reactifact import Budget, Context
    from reactifact.recipes import MemoryStore
    from reactifact.runtime import Runtime

    CALLS.clear()
    llm = ScriptedLLM(
        [
            '{"target":"k8s"}',
            '{"type":"tool_call","tool":"kubectl_restart","args":'
            '{"deployment":"api","namespace":"default"}}',
            '{"type":"answer","text":"Restart requested for api."}',
        ]
    )
    ctx = Context(resources=build_resources(llm, "admin1", tmp_path))
    runtime = Runtime(
        ctx,
        groups=list(FLOW.groups),
        dispatcher=MemoryStore.dispatch,
        budget=Budget(max_runs=200, max_tool_calls=12),
    )
    msg = ctx.create(UserMsg(text="restart api in default"))
    asyncio.run(runtime.arun())
    approvals = [
        q for q in ctx.list_artifacts(PendingQuestion) if q.data.kind == "approve"
    ]
    assert len(approvals) == 1
    assert approvals[0].data.notes["policy_code"] == "APPROVAL_REQUIRED"
    assert "kubectl_restart" not in CALLS
    ctx.resume(approvals[0].id, "yes")
    asyncio.run(runtime.arun())
    assert CALLS["kubectl_restart"] == 1
    assert _answers_for(ctx, msg.id)


def test_outbox_ledger_demo_covers_happy_failure_retry_and_redelivery() -> None:
    from examples.outbox.ledger import (
        failure_then_retry,
        happy_path,
        settled_redelivery,
    )

    assert asyncio.run(happy_path()) == {
        "action_status": "dispatched",
        "intent_status": "succeeded",
        "attempts": ["succeeded"],
        "calls": 1,
    }
    retry = asyncio.run(failure_then_retry())
    assert retry["failed_action_status"] == "failed"
    assert retry["failed_intent_status"] == "pending"
    assert retry["failed_attempts"] == ["failed"]
    assert retry["action_status"] == "dispatched"
    assert retry["intent_status"] == "succeeded"
    assert retry["attempts"] == ["failed", "succeeded"]
    assert retry["calls"] == 2
    assert asyncio.run(settled_redelivery()) == {
        "action_status": "dispatched",
        "calls": 0,
        "attempts": 1,
    }


def test_support_quarantine_scenario_seeds_owned_review_queue(
    tmp_path: Path,
) -> None:
    from examples.support.models import Reply
    from examples.support.quarantine import seed_quarantine
    from reactifact.tracing import TraceStore

    path = tmp_path / "support-quarantine.db"
    context, entries = seed_quarantine(path)
    assert context.list_artifacts(Reply) == []
    assert len(entries) == 1
    entry = entries[0]
    assert entry.expectation_id == "refund-supported-currency"
    assert entry.owner == "team:payments"
    assert entry.status == "unresolved"

    store = TraceStore(str(path))
    try:
        queue = asyncio.run(store.quarantine_queue(status="unresolved"))
    finally:
        store.close()
    assert queue["total"] == 1
    item = queue["items"][0]
    assert item["owner"] == "team:payments"
    assert item["status"] == "unresolved"
    assert item["asked_in_run_id"]
    assert item["age_ms"] is not None


def test_reliability_proof_example_runs_offline() -> None:
    from examples.reliability_proof import run_reliability_proof

    report = asyncio.run(run_reliability_proof())
    provenance = report["provenance"]
    assert provenance["answer"] == "approve ORD-1042"
    assert provenance["why"] == "Answer -> supported_by -> approve"
    assert provenance["reproducible"] is True
    assert provenance["report_matches"] is True
    redelivery = report["redelivery"]
    assert redelivery == {
        "action_status": "dispatched",
        "intent_status": "succeeded",
        "external_calls": 0,
        "ledger_attempts": 1,
    }
    scenario = report["scenario"]
    assert scenario == {
        "redacted_token": "[redacted]",
        "written_types": ["PromptOutput"],
        "verified_answer": "HELLO",
        "verified": True,
    }


def test_fork_and_diff_example_runs_offline() -> None:
    from examples.fork_and_diff import run_fork_and_diff

    report = asyncio.run(run_fork_and_diff())
    assert report["checkpoint_author"] == "draft"
    assert report["checkpoint_version"] == 1
    assert len(report["base_calls"]) == 2
    assert {tone: len(calls) for tone, calls in report["fork_calls"].items()} == {
        "concise": 1,
        "bold": 1,
    }
    assert report["total_calls"] == 4
    assert report["draft_calls"] == 1
    assert report["draft_unchanged"] is True
    assert report["reviews"] == {
        "concise": "CONCISE: DRAFT(distributed tracing)",
        "bold": "BOLD: DRAFT(distributed tracing)",
    }
    assert set(report["diff"]["changed"]) == {"style:1", "review:1"}


def test_article_047_example_runs_offline() -> None:
    from examples.article_047 import chain_and_fanout_demo, quarantine_demo

    assert chain_and_fanout_demo() == "REFUND 42|allowed=True|len=9"
    report = quarantine_demo()
    assert report == {
        "markers": 1,
        "receipts": 0,
        "owner": "team:payments",
        "status_before": "unresolved",
        "status_after": "acknowledged",
        "actor": "ops",
    }


def test_support_refund_ledger_can_opt_into_postgres_effect_ledger(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    import examples.support.services as services
    from examples.support.models import Decision
    from examples.support.pipeline import build_resources

    created: dict[str, Any] = {}

    class FakePostgresLedger:
        def __init__(self, dsn: str) -> None:
            self.dsn = dsn
            self.closed = False
            created["dsn"] = dsn

        def reserve_intent(self, order_id: str, **kwargs: Any) -> tuple[Any, bool]:
            from reactifact.recipes import EffectIntent

            return (
                EffectIntent(
                    order_id=order_id,
                    kind=kwargs.get("kind", "refund"),
                    idempotency_key=f"refund:{order_id}",
                    payload=dict(kwargs.get("payload") or {}),
                ),
                True,
            )

        def get_intent(self, order_id: str, **kwargs: Any) -> Any:
            return None

        def attempts(self, order_id: str, **kwargs: Any) -> list[Any]:
            return []

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(services, "PostgresEffectLedger", FakePostgresLedger)
    monkeypatch.setenv("SUPPORT_LEDGER_DSN", "postgresql://support/db")
    resources = build_resources()
    ledger = resources.require(services.RefundLedger)
    assert isinstance(ledger.ledger, FakePostgresLedger)
    assert ledger.ledger.dsn == "postgresql://support/db"
    decision = Decision(
        order_id="ORD-1",
        approved=True,
        needs_approval=False,
        amount=89.0,
        reason="ok",
        window_days=30,
        auto_refund_limit=100.0,
        refund_key="refund:ORD-1",
    )
    intent = ledger.reserve(decision)
    assert intent.idempotency_key == "refund:ORD-1"
    ledger.close()
    assert ledger.ledger.closed

    monkeypatch.delenv("SUPPORT_LEDGER_DSN")
    sqlite_ledger = services.RefundLedger(tmp_path / "ledger.db")
    try:
        assert not isinstance(sqlite_ledger.ledger, FakePostgresLedger)
    finally:
        sqlite_ledger.close()
