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


class WrongAmountLLM:
    """A model that tries to change the refund amount; the code must reject it."""

    model = "wrong-amount"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {"text": "Polished: refund $999.00 for order ORD-1042 approved."}
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class DroppedOrderLLM:
    """A model that drops the order id; the code must fall back to facts."""

    model = "dropped-order"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps({"text": "Polished: your $89.00 refund is approved."})
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class SmuggledAmountLLM:
    """Correct tokens plus an extra fabricated amount in another format."""

    model = "smuggled-amount"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {
                    "text": (
                        "Polished: refund $89.00 for order ORD-1042; "
                        "fees bring it to $1,000."
                    )
                }
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class OtherCurrencyLLM:
    """Correct id and amount, plus a different-currency duplicate."""

    model = "other-currency"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {
                    "text": (
                        "Polished: refund $89.00 (€89.00) for order ORD-1042 approved."
                    )
                }
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class RepeatedAmountLLM:
    """All expected tokens plus the same formatted amount a second time."""

    model = "repeated-amount"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {
                    "text": (
                        "Polished: refund $89.00 for order ORD-1042 in 3–5 "
                        "business days; the $89.00 refund is approved."
                    )
                }
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class BareAmountLLM:
    """Same amount rendered once with currency and once bare."""

    model = "bare-amount"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {
                    "text": (
                        "Polished: refund $89.00 (89.00) for order ORD-1042 "
                        "in 3–5 business days."
                    )
                }
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


class LocaleAmountLLM:
    """Extra amount in a different dot-separator locale format."""

    model = "locale-amount"

    async def complete(self, request):
        from reactifact.providers import LLMResponse

        return LLMResponse(
            text=json.dumps(
                {
                    "text": (
                        "Polished: refund $89.00 for order ORD-1042 in 3–5 "
                        "business days; fees $1.000."
                    )
                }
            )
        )

    async def stream(self, request):
        from reactifact.providers import LLMResponseChunk

        yield LLMResponseChunk(text='{"text": "Polished"}')


def test_negative_llm_paths_keep_decision_amount_and_order_id():
    from examples.support.models import Decision

    cases = [
        (WrongAmountLLM(), "$999.00"),
        (DroppedOrderLLM(), None),
        (SmuggledAmountLLM(), "$1,000"),
        (OtherCurrencyLLM(), "€89.00"),
        (RepeatedAmountLLM(), None),
        (BareAmountLLM(), "(89.00)"),
        (LocaleAmountLLM(), "$1.000"),
    ]
    for llm, forbidden in cases:
        result = asyncio.run(
            ScenarioLab(build_app(llm=llm)).run(
                Question(text="refund ORD-1042", order_id="ORD-1042")
            )
        )
        decision = result.context.latest(Decision)
        reply = result.artifacts(Reply).exists()
        assert decision is not None
        assert reply.amount == decision.data.amount == 89.0
        assert reply.order_id == decision.data.order_id == "ORD-1042"
        assert "$89.00" in reply.text
        assert reply.text.count("$89.00") == 1
        assert "ORD-1042" in reply.text
        assert "Polished:" not in reply.text
        if forbidden is not None:
            assert forbidden not in reply.text


def test_decision_and_refund_key_are_stable_across_sessions():
    from examples.support.models import Decision

    def run() -> tuple[object, object]:
        result = asyncio.run(
            ScenarioLab(build_app()).run(
                Question(text="refund ORD-1042", order_id="ORD-1042")
            )
        )
        decision = result.context.latest(Decision)
        assert decision is not None
        return decision, result

    first, _ = run()
    second, _ = run()
    assert first.id == second.id == "decision:ORD-1042"
    assert first.data.query_id != second.data.query_id
    assert first.data.refund_key == second.data.refund_key
    assert first.data.refund_key == "refund:ORD-1042"
    assert first.data.policy_version


def test_approval_is_bound_to_decision_hash_and_expires(tmp_path):
    from datetime import timedelta

    from examples.support.models import Decision
    from examples.support.steps import approval_rejection, approval_state
    from reactifact import Artifact
    from reactifact.audit import data_hash
    from reactifact.recipes import ApprovalState

    chat = build_chat(
        store=SessionStore(InMemoryKVBackend()),
        trace_store=TraceStore(str(tmp_path / "traces.db")),
    )
    first = asyncio.run(chat.invoke("I'd like a refund for ORD-2087", session_id="s1"))
    assert first["waiting"] is True

    view = asyncio.run(chat.session("s1"))
    pending = view.context.latest_pending_question()
    assert pending is not None
    notes = pending.data.notes
    assert notes["decision_id"] == "decision:ORD-2087"
    assert notes["order_id"] == "ORD-2087"
    assert notes["amount"] == 349.0
    assert notes["ttl_seconds"] == 3600
    decision_artifact = view.context.get(notes["decision_id"])
    assert decision_artifact is not None
    decision = decision_artifact.data
    assert isinstance(decision, Decision)
    assert notes["decision_hash"] == data_hash(decision)
    assert notes["decision_hash_algorithm"] == "sha256"
    assert notes["decision_hash_canonicalization"] == "canonical-json-v1"
    assert notes["policy_version"] == decision.policy_version
    assert notes["refund_key"] == decision.refund_key

    answered = Artifact(
        pending.data.model_copy(update={"answered": True, "resolution": "yes"}),
        id=pending.id,
        created_at=pending.created_at,
    )
    assert approval_rejection(answered, decision_artifact) == ""
    assert approval_state(answered, decision_artifact) is None

    expired_at = pending.created_at + timedelta(seconds=3601)
    assert approval_state(answered, decision_artifact, now=expired_at) is (
        ApprovalState.EXPIRED
    )
    expired = approval_rejection(
        answered,
        decision_artifact,
        now=expired_at,
    )
    assert "expired" in expired

    changed_decision = Artifact(
        decision.model_copy(update={"amount": decision.amount + 100.0}),
        id=decision_artifact.id,
    )
    assert approval_state(answered, changed_decision) is ApprovalState.STALE
    changed = approval_rejection(answered, changed_decision)
    assert "changed" in changed

    foreign = Artifact(
        pending.data.model_copy(
            update={
                "answered": True,
                "resolution": "yes",
                "notes": {
                    **notes,
                    "decision_hash_canonicalization": "future-v9",
                },
            }
        ),
        id=pending.id,
        created_at=pending.created_at,
    )
    assert approval_state(foreign, decision_artifact) is ApprovalState.UNVERIFIABLE
    assert "canonicalization" in approval_rejection(foreign, decision_artifact)

    missing_notes = Artifact(
        pending.data.model_copy(
            update={"answered": True, "resolution": "yes", "notes": {}}
        ),
        id=pending.id,
        created_at=pending.created_at,
    )
    assert (
        approval_state(missing_notes, decision_artifact) is ApprovalState.UNVERIFIABLE
    )
    assert "decision binding" in approval_rejection(missing_notes, decision_artifact)

    missing_hash = Artifact(
        pending.data.model_copy(
            update={
                "answered": True,
                "resolution": "yes",
                "notes": {
                    key: value for key, value in notes.items() if key != "decision_hash"
                },
            }
        ),
        id=pending.id,
        created_at=pending.created_at,
    )
    assert approval_state(missing_hash, decision_artifact) is ApprovalState.UNVERIFIABLE
    assert "decision hash" in approval_rejection(missing_hash, decision_artifact)

    legacy = Artifact(
        pending.data.model_copy(
            update={
                "answered": True,
                "resolution": "yes",
                "notes": {
                    key: value
                    for key, value in notes.items()
                    if key
                    not in {
                        "decision_hash_algorithm",
                        "decision_hash_canonicalization",
                    }
                },
            }
        ),
        id=pending.id,
        created_at=pending.created_at,
    )
    assert approval_state(legacy, decision_artifact) is ApprovalState.LEGACY
    assert approval_rejection(legacy, decision_artifact) == ""

    tampered_legacy = Artifact(
        legacy.data.model_copy(
            update={"notes": {**legacy.data.notes, "decision_hash": "bad"}}
        ),
        id=legacy.id,
        created_at=legacy.created_at,
    )
    assert approval_state(tampered_legacy, decision_artifact) is ApprovalState.STALE


def test_finalize_records_stale_approval_state_not_rejection() -> None:
    from examples.support.models import Decision, Order, Policy
    from examples.support.steps import finalize
    from reactifact import Context, PendingQuestion, Progress
    from reactifact.audit import data_hash
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes import ApprovalDecision, ApprovalState

    context = Context()
    order = context.create(
        Order(
            order_id="ORD-1",
            customer="c",
            item="item",
            total=349.0,
        ),
        id="order:ORD-1",
    )
    policy = context.create(Policy(order_id="ORD-1"), id="policy:ORD-1")
    decision = Decision(
        order_id="ORD-1",
        approved=True,
        needs_approval=True,
        amount=349.0,
        reason="over limit",
        window_days=30,
        auto_refund_limit=100.0,
        policy_version="p1",
        refund_key="refund:ORD-1",
    )
    decision_artifact = context.create(decision, id="decision:ORD-1")
    pending = context.create(
        PendingQuestion(
            question="approve?",
            kind=QuestionKind.APPROVAL,
            answered=True,
            resolution="yes",
            notes={
                "decision_id": decision_artifact.id,
                "decision_hash": data_hash(decision),
                "decision_hash_algorithm": "sha256",
                "decision_hash_canonicalization": "canonical-json-v1",
                "ttl_seconds": 3600,
            },
        ),
        id="approval:decision:ORD-1",
    )
    # The decision changes after the manager answered: the approval is stale.
    context.update(
        decision_artifact.id,
        decision.model_copy(update={"amount": 400.0}),
    )
    decision_artifact = context.get(decision_artifact.id)
    answer = context.create(
        ApprovalDecision(
            question_id=pending.id,
            decision="approve",
            confidence=1.0,
        ),
        id="approval:answer",
    )
    result = asyncio.run(
        finalize(
            answer,
            decision_artifact,
            order,
            policy,
            context,
            Progress(lambda message, **data: None),
        )
    )
    assert result is not None
    reply_artifact = result.value
    reply = reply_artifact.data
    assert isinstance(reply, Reply)
    assert reply.approval_state is ApprovalState.STALE
    assert reply.approved is False
    assert reply.model_dump()["approval_state"] == "stale"
    assert reply.approval_hash_canonicalization == "canonical-json-v1"


def test_finalize_accepts_legacy_approval_and_marks_legacy_state() -> None:
    from examples.support.models import Decision, Order, Policy
    from examples.support.steps import finalize
    from reactifact import Context, PendingQuestion, Progress
    from reactifact.audit import data_hash
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes import ApprovalDecision, ApprovalState

    context = Context()
    order = context.create(
        Order(order_id="ORD-2", customer="c", item="item", total=349.0),
        id="order:ORD-2",
    )
    policy = context.create(Policy(order_id="ORD-2"), id="policy:ORD-2")
    decision = Decision(
        order_id="ORD-2",
        approved=True,
        needs_approval=True,
        amount=349.0,
        reason="over limit",
        window_days=30,
        auto_refund_limit=100.0,
        policy_version="p1",
        refund_key="refund:ORD-2",
    )
    decision_artifact = context.create(decision, id="decision:ORD-2")
    pending = context.create(
        PendingQuestion(
            question="approve?",
            kind=QuestionKind.APPROVAL,
            answered=True,
            resolution="yes",
            notes={
                "decision_id": decision_artifact.id,
                "decision_hash": data_hash(decision),
                "ttl_seconds": 3600,
            },
        ),
        id="approval:decision:ORD-2",
    )
    answer = context.create(
        ApprovalDecision(question_id=pending.id, decision="approve", confidence=1.0),
        id="approval:answer:2",
    )
    result = asyncio.run(
        finalize(
            answer,
            decision_artifact,
            order,
            policy,
            context,
            Progress(lambda message, **data: None),
        )
    )
    assert result is not None
    reply = result.value.data
    assert isinstance(reply, Reply)
    assert reply.approval_state is ApprovalState.LEGACY
    assert reply.approved is True
    assert reply.model_dump()["approval_state"] == "legacy"
    assert reply.approval_hash_canonicalization == "canonical-json-v1"


def test_support_receipt_surfaces_pre_registered_expectations_and_versions(tmp_path):
    from examples.support.models import Decision
    from examples.support.pipeline import FLOW
    from examples.support.receipt import (
        PROMPT_VERSION,
        build_support_receipt,
        latest_reply,
        receipt_summary,
    )
    from examples.support.services import RefundLedger
    from reactifact.expectations import ExpectationManifest
    from reactifact.types import type_id_of

    app = build_app()
    result = asyncio.run(
        ScenarioLab(app).run(Question(text="refund ORD-1042", order_id="ORD-1042"))
    )
    ledger = app.resources.require(RefundLedger)
    intent = ledger.intent("ORD-1042")
    decision = result.context.latest(Decision)
    assert intent is not None and decision is not None
    assert intent.idempotency_key == "refund:ORD-1042"
    assert intent.status.value == "pending"
    assert intent.payload["amount"] == decision.data.amount
    assert intent.payload["currency"] == decision.data.currency
    assert ledger.attempts("ORD-1042") == []
    reply = latest_reply(result.context)
    assert reply is not None
    manifest = FLOW.expectation_manifest()
    assert {item.id for item in manifest.expectations} == {
        "refund-non-negative",
        "refund-supported-currency",
    }
    assert {item.artifact_type_id for item in manifest.expectations} == {
        type_id_of(Decision)
    }
    seeded = result.context.latest(ExpectationManifest)
    assert seeded is not None
    assert seeded.data.manifest_sha256 == manifest.manifest_sha256

    report = build_support_receipt(result.context, reply)
    assert report.hash_algorithm == "sha256"
    assert report.hash_canonicalization == "canonical-json-v1"
    assert report.hash_scope
    assert report.code_version
    assert report.prompt_version == PROMPT_VERSION
    assert report.metadata["policy_version"]
    decision = result.context.latest(Decision)
    assert decision is not None
    assert report.metadata["policy_version"] == decision.data.policy_version
    assert [item.manifest_sha256 for item in report.expectation_manifests] == [
        manifest.manifest_sha256
    ]
    assert report.expectation_results == []
    summary = receipt_summary(report)
    assert any("canonical-json-v1" in line for line in summary)
    assert any("expectations: manifest=" in line for line in summary)


def test_support_refund_ledger_records_business_key_intent() -> None:
    from examples.support.models import Decision
    from examples.support.services import RefundLedger

    app = build_app()
    result = asyncio.run(
        ScenarioLab(app).run(Question(text="refund ORD-1042", order_id="ORD-1042"))
    )
    decision = result.context.latest(Decision)
    ledger = app.resources.require(RefundLedger)
    intent = ledger.intent("ORD-1042")
    assert decision is not None and intent is not None
    assert intent.idempotency_key == "refund:ORD-1042"
    assert intent.status.value == "pending"
    assert intent.payload["amount"] == decision.data.amount
    assert intent.payload["currency"] == decision.data.currency
    assert intent.payload["refund_key"] == decision.data.refund_key
    assert ledger.attempts("ORD-1042") == []

    denied = asyncio.run(
        ScenarioLab(app).run(Question(text="refund ORD-3301", order_id="ORD-3301"))
    )
    assert denied.context.latest(Decision) is not None
    assert ledger.intent("ORD-3301") is None


def test_support_expectation_blocks_unsupported_currency(tmp_path):
    import shutil
    from pathlib import Path

    from examples.support.models import Decision
    from reactifact.expectations import ExpectationResult

    source = Path(__file__).resolve().parents[1] / "examples" / "support" / "data"
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(source / "policy.json", data / "policy.json")
    shutil.copy(source / "policy.md", data / "policy.md")
    orders = json.loads((source / "orders.json").read_text(encoding="utf-8"))
    orders[0]["currency"] = "XYZ"
    (data / "orders.json").write_text(json.dumps(orders), encoding="utf-8")

    result = asyncio.run(
        ScenarioLab(build_app(data_dir=data)).run(
            Question(text="refund ORD-1042", order_id="ORD-1042")
        )
    )
    assert result.errors.count() == 1
    error = result.errors.expected("decide").error or ""
    assert "refund-supported-currency" in error
    assert result.context.latest(Decision) is None
    assert result.context.latest(ExpectationResult) is None


def test_support_receipt_matches_decision_to_reply_query():
    from examples.support.models import Decision, Reply
    from examples.support.receipt import build_support_receipt
    from reactifact import Context

    context = Context()
    first_reply = context.create(
        Reply(order_id="ORD-1", query_id="q1", text="first"), id="reply:1"
    )
    context.create(
        Decision(
            order_id="ORD-1",
            query_id="q1",
            approved=True,
            needs_approval=False,
            amount=10.0,
            reason="ok",
            window_days=30,
            auto_refund_limit=100.0,
            policy_version="policy-1",
            refund_key="refund:ORD-1",
        ),
        id="decision:ORD-1",
    )
    context.create(
        Decision(
            order_id="ORD-2",
            query_id="q2",
            approved=True,
            needs_approval=False,
            amount=20.0,
            reason="ok",
            window_days=30,
            auto_refund_limit=100.0,
            policy_version="policy-2",
            refund_key="refund:ORD-2",
        ),
        id="decision:ORD-2",
    )
    report = build_support_receipt(context, first_reply)
    assert report.metadata["policy_version"] == "policy-1"


def test_support_web_receipt_endpoint(tmp_path):
    from examples.support.web import create_app
    from fastapi.testclient import TestClient

    app = create_app(store_dir=tmp_path)
    asyncio.run(app.state.chat.invoke("refund ORD-1042", session_id="s1"))
    with TestClient(app) as client:
        response = client.get("/api/support/receipt/s1")
        assert response.status_code == 200
        payload = response.json()
        assert payload["hash_algorithm"] == "sha256"
        assert payload["hash_canonicalization"] == "canonical-json-v1"
        assert payload["metadata"]["policy_version"]
        assert payload["expectation_manifests"]
        assert payload["expectation_manifests"][0]["manifest_sha256"]
        assert client.get("/api/support/receipt/missing").status_code == 404


def test_approval_state_vector_pins_legacy_and_unverifiable_rows() -> None:
    from examples.support.models import Decision, Order, Policy
    from examples.support.steps import approval_rejection, approval_state, finalize
    from reactifact import Context, PendingQuestion, Progress
    from reactifact.audit import data_hash
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes import ApprovalDecision, ApprovalState

    def run_row(
        make_notes,
        expected_state: ApprovalState,
        problem_fragment: str,
        expected_approved: bool,
    ) -> None:
        context = Context()
        order = context.create(
            Order(order_id="ORD-V", customer="c", item="item", total=349.0),
            id="order:ORD-V",
        )
        policy = context.create(Policy(order_id="ORD-V"), id="policy:ORD-V")
        decision = Decision(
            order_id="ORD-V",
            approved=True,
            needs_approval=True,
            amount=349.0,
            reason="over limit",
            window_days=30,
            auto_refund_limit=100.0,
            policy_version="p1",
            refund_key="refund:ORD-V",
        )
        decision_artifact = context.create(decision, id="decision:ORD-V")
        base_notes = {
            "decision_id": decision_artifact.id,
            "decision_hash": data_hash(decision),
            "ttl_seconds": 3600,
        }
        notes = make_notes(base_notes)
        pending = context.create(
            PendingQuestion(
                question="approve?",
                kind=QuestionKind.APPROVAL,
                answered=True,
                resolution="yes",
                notes=notes,
            ),
            id="approval:decision:ORD-V",
        )
        answer = context.create(
            ApprovalDecision(
                question_id=pending.id,
                decision="approve",
                confidence=1.0,
            ),
            id="approval:answer:ORD-V",
        )

        assert approval_state(pending, decision_artifact) is expected_state
        problem = approval_rejection(pending, decision_artifact)
        if problem_fragment:
            assert problem_fragment in problem
        else:
            assert problem == ""

        result = asyncio.run(
            finalize(
                answer,
                decision_artifact,
                order,
                policy,
                context,
                Progress(lambda message, **data: None),
            )
        )
        assert result is not None
        reply = result.value.data
        assert isinstance(reply, Reply)
        assert reply.approval_state is expected_state
        assert reply.approved is expected_approved

    run_row(lambda notes: dict(notes), ApprovalState.LEGACY, "", True)
    run_row(
        lambda notes: {"decision_id": notes["decision_id"]},
        ApprovalState.UNVERIFIABLE,
        "decision hash",
        False,
    )
    # One row per canonicalization version: every new tag must add its own
    # vector; this future-v9 row is only the unknown-tag/manual-review case.
    run_row(
        lambda notes: {
            **notes,
            "decision_hash_algorithm": "sha256",
            "decision_hash_canonicalization": "future-v9",
        },
        ApprovalState.UNVERIFIABLE,
        "unsupported hash canonicalization",
        False,
    )


def test_finalize_marks_unverifiable_approval() -> None:
    from examples.support.models import Decision, Order, Policy
    from examples.support.steps import finalize
    from reactifact import Context, PendingQuestion, Progress
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes import ApprovalDecision, ApprovalState

    context = Context()
    order = context.create(
        Order(order_id="ORD-3", customer="c", item="item", total=349.0),
        id="order:ORD-3",
    )
    policy = context.create(Policy(order_id="ORD-3"), id="policy:ORD-3")
    decision = Decision(
        order_id="ORD-3",
        approved=True,
        needs_approval=True,
        amount=349.0,
        reason="over limit",
        window_days=30,
        auto_refund_limit=100.0,
        policy_version="p1",
        refund_key="refund:ORD-3",
    )
    decision_artifact = context.create(decision, id="decision:ORD-3")
    pending = context.create(
        PendingQuestion(
            question="approve?",
            kind=QuestionKind.APPROVAL,
            answered=True,
            resolution="yes",
            notes={"decision_id": decision_artifact.id},
        ),
        id="approval:decision:ORD-3",
    )
    answer = context.create(
        ApprovalDecision(question_id=pending.id, decision="approve", confidence=1.0),
        id="approval:answer:3",
    )
    result = asyncio.run(
        finalize(
            answer,
            decision_artifact,
            order,
            policy,
            context,
            Progress(lambda message, **data: None),
        )
    )
    assert result is not None
    reply = result.value.data
    assert isinstance(reply, Reply)
    assert reply.approval_state is ApprovalState.UNVERIFIABLE
    assert reply.approved is False
    assert "couldn't verify" in reply.text
    assert reply.approval_hash_canonicalization == ""


def test_unverifiable_approval_carries_stable_reason_code() -> None:
    from examples.support.models import Decision, Order, Policy
    from examples.support.steps import approval_reason_code, finalize
    from reactifact import Context, PendingQuestion, Progress
    from reactifact.audit import data_hash
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes import (
        APPROVAL_REASON_CODES,
        ApprovalDecision,
        ApprovalReasonCode,
        ApprovalState,
    )

    def run_case(make_notes, expected_state, expected_code):
        context = Context()
        order = context.create(
            Order(order_id="ORD-R", customer="c", item="item", total=349.0),
            id="order:ORD-R",
        )
        policy = context.create(Policy(order_id="ORD-R"), id="policy:ORD-R")
        decision = Decision(
            order_id="ORD-R",
            approved=True,
            needs_approval=True,
            amount=349.0,
            reason="over limit",
            window_days=30,
            auto_refund_limit=100.0,
            policy_version="p1",
            refund_key="refund:ORD-R",
        )
        decision_artifact = context.create(decision, id="decision:ORD-R")
        base = {
            "decision_id": decision_artifact.id,
            "decision_hash": data_hash(decision),
            "ttl_seconds": 3600,
        }
        pending = context.create(
            PendingQuestion(
                question="approve?",
                kind=QuestionKind.APPROVAL,
                answered=True,
                resolution="yes",
                notes=make_notes(base),
            ),
            id="approval:decision:ORD-R",
        )
        answer = context.create(
            ApprovalDecision(
                question_id=pending.id,
                decision="approve",
                confidence=1.0,
            ),
            id="approval:answer:ORD-R",
        )
        result = asyncio.run(
            finalize(
                answer,
                decision_artifact,
                order,
                policy,
                context,
                Progress(lambda message, **data: None),
            )
        )
        assert result is not None
        return pending, decision_artifact, result.value.data

    valid_tags = {
        "decision_hash_algorithm": "sha256",
        "decision_hash_canonicalization": "canonical-json-v1",
    }
    cases = [
        (
            lambda notes: {"decision_hash": notes["decision_hash"]},
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.MISSING_DECISION_BINDING,
        ),
        (
            lambda notes: {"decision_id": notes["decision_id"]},
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.MISSING_HASH,
        ),
        (
            lambda notes: {
                **notes,
                "decision_hash_algorithm": "sha256",
                "decision_hash_canonicalization": "",
            },
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.MISSING_CANONICALIZATION,
        ),
        (
            lambda notes: {
                **notes,
                "decision_hash_algorithm": "",
                "decision_hash_canonicalization": "canonical-json-v1",
            },
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.MISSING_HASH_ALGORITHM,
        ),
        (
            lambda notes: {
                **notes,
                "decision_hash_algorithm": "md5",
                "decision_hash_canonicalization": "canonical-json-v1",
            },
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.UNSUPPORTED_HASH_ALGORITHM,
        ),
        (
            lambda notes: {
                **notes,
                "decision_hash_algorithm": "sha256",
                "decision_hash_canonicalization": "future-v9",
            },
            ApprovalState.UNVERIFIABLE,
            ApprovalReasonCode.UNSUPPORTED_CANONICALIZATION,
        ),
        (
            lambda notes: {**notes, **valid_tags},
            ApprovalState.APPROVED,
            None,
        ),
    ]
    for make_notes, expected_state, expected_code in cases:
        pending, decision_artifact, reply = run_case(
            make_notes, expected_state, expected_code
        )
        assert isinstance(reply, Reply)
        assert reply.approval_state is expected_state
        if expected_state is ApprovalState.UNVERIFIABLE:
            code = reply.approval_reason_code
            assert code is not None and code.value
            assert code is expected_code
            assert code in APPROVAL_REASON_CODES
            assert approval_reason_code(pending, decision_artifact) is code
            assert reply.model_dump(mode="json")["approval_reason_code"] == code.value
        else:
            assert reply.approval_reason_code is None


def test_old_unverifiable_reply_fixture_stays_valid_without_reason_code() -> None:
    from pathlib import Path

    from reactifact.recipes import ApprovalState

    path = Path(__file__).resolve().parent / "fixtures" / "approval_reply_v0.json"
    reply = Reply.model_validate_json(path.read_text(encoding="utf-8"))
    assert reply.approval_state is ApprovalState.UNVERIFIABLE
    assert reply.approval_reason_code is None
    assert str(reply.approval_state) == "unverifiable"
    assert reply.model_dump(mode="json")["approval_state"] == "unverifiable"


def test_pending_approval_is_surfaced_stale_before_finalize() -> None:
    from datetime import timedelta

    from examples.support.models import Decision
    from examples.support.pipeline import support_state, terminal_reply
    from examples.support.steps import pending_approval_state
    from reactifact.recipes import ApprovalState

    result = asyncio.run(
        build_app().arun(
            Question(text="I'd like a refund for ORD-2087", order_id="ORD-2087")
        )
    )
    context = result.context
    pending = context.latest_pending_question()
    decision = context.latest(Decision)
    assert pending is not None and not pending.data.answered
    assert decision is not None
    assert pending_approval_state(context) is None
    assert (
        pending_approval_state(context, now=pending.created_at + timedelta(hours=2))
        is ApprovalState.EXPIRED
    )

    payload = terminal_reply(context, "msg")
    assert payload["waiting"] is True
    assert payload["stale"] is False
    assert payload["approval_state"] == ""
    assert support_state(context)["stale"] is False

    context.update(
        decision.id,
        decision.data.model_copy(update={"amount": decision.data.amount + 50.0}),
    )
    assert pending_approval_state(context) is ApprovalState.STALE
    stale_payload = terminal_reply(context, "msg")
    assert stale_payload["waiting"] is True
    assert stale_payload["stale"] is True
    assert stale_payload["approval_state"] == "stale"
    assert "no longer valid" in stale_payload["reply"]
    assert support_state(context)["stale"] is True
    assert support_state(context)["approval_state"] == "stale"
