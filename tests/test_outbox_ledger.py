"""Outbox + EffectLedger dispatcher integration."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel
from reactifact import (
    Artifact,
    Context,
    DispatchOutcome,
    DispatchUnknownError,
    Flow,
    Outbox,
    PendingAction,
    RuntimeResources,
)
from reactifact.recipes import (
    EffectLedger,
    IntentStatus,
    LedgerOutboxDispatcher,
)


class Order(BaseModel):
    order_id: str
    amount: str


class Refund(BaseModel):
    order_id: str
    amount: str


class Receipt(BaseModel):
    order_id: str


async def make_refund(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[Refund]]:
    oid = order.data.order_id
    return (
        Artifact(Receipt(order_id=oid), id=f"receipt:{oid}"),
        Outbox(
            Refund(order_id=oid, amount=order.data.amount),
            kind="refund",
            idempotency_key=f"refund:{oid}",
        ),
    )


def _flow() -> Flow:
    flow = Flow("ledger-outbox")
    order = flow.input(Order)
    flow.output(flow.node(make_refund, inputs={"order": order}, name="refund"))
    return flow


def _context(order_id: str = "ORD-1") -> Context:
    context = Context(resources=RuntimeResources())
    context.create(Order(order_id=order_id, amount="12.00"), id=f"order:{order_id}")
    return context


def test_ledger_outbox_dispatcher_sends_once_and_settles_ledger(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, str]] = []

    async def execute(context: Context, action: Artifact[PendingAction]) -> None:
        calls.append((action.data.idempotency_key, str(action.data.payload["amount"])))

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            context = _context()
            dispatcher = LedgerOutboxDispatcher(ledger, execute)
            runtime = (
                _flow().compile(validate=False).runtime(context, dispatcher=dispatcher)
            )
            await runtime.arun()

            action = context.get("action:refund:ORD-1")
            assert action is not None
            assert action.data.status == "dispatched"
            assert calls == [("refund:ORD-1", "12.00")]
            intent = ledger.get_intent("ORD-1")
            assert intent is not None
            assert intent.status is IntentStatus.SUCCEEDED
            assert intent.idempotency_key == "refund:ORD-1"
            assert intent.payload["amount"] == "12.00"
            attempts = ledger.attempts("ORD-1")
            assert len(attempts) == 1
            assert attempts[0].status == "succeeded"

    asyncio.run(scenario())


def test_ledger_outbox_dispatcher_failure_then_retry(tmp_path: Path) -> None:
    calls: list[str] = []
    attempts_left = {"fail": 1}

    async def execute(
        context: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome | None:
        calls.append(action.data.idempotency_key)
        if attempts_left["fail"]:
            attempts_left["fail"] = 0
            return DispatchOutcome.failed("provider temporarily unavailable")
        return None

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            context = _context("ORD-2")
            dispatcher = LedgerOutboxDispatcher(ledger, execute)
            runtime = (
                _flow().compile(validate=False).runtime(context, dispatcher=dispatcher)
            )
            with pytest.raises(RuntimeError, match="provider temporarily"):
                await runtime.arun()

            action = context.get("action:refund:ORD-2")
            assert action is not None
            assert action.data.status == "failed"
            intent = ledger.get_intent("ORD-2")
            assert intent is not None
            assert intent.status is IntentStatus.PENDING
            assert [a.status for a in ledger.attempts("ORD-2")] == ["failed"]
            assert (
                "provider temporarily unavailable" in ledger.attempts("ORD-2")[0].error
            )
            assert calls == ["refund:ORD-2"]

            context.retry_action(action.id)
            await runtime.flush_pending_actions()
            assert context.get("action:refund:ORD-2").data.status == "dispatched"
            assert calls == ["refund:ORD-2", "refund:ORD-2"]
            assert ledger.get_intent("ORD-2").status is IntentStatus.SUCCEEDED
            assert [a.status for a in ledger.attempts("ORD-2")] == [
                "failed",
                "succeeded",
            ]

    asyncio.run(scenario())


def test_ledger_outbox_dispatcher_skips_settled_and_rejects_failed_intent(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    async def execute(context: Context, action: Artifact[PendingAction]) -> None:
        calls.append(action.data.idempotency_key)

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            # Simulate a crash after the external effect succeeded but before
            # the outbox marked PendingAction dispatched: ledger is already
            # settled, the action is re-delivered when the turn runs.
            ledger.reserve_intent("ORD-3", payload={"order_id": "ORD-3"})
            attempt = ledger.start_attempt("ORD-3")
            ledger.finish_attempt(attempt.attempt_id, status="succeeded")
            ledger.settle_intent("ORD-3", status="succeeded")

            context = _context("ORD-3")
            dispatcher = LedgerOutboxDispatcher(ledger, execute)
            runtime = (
                _flow().compile(validate=False).runtime(context, dispatcher=dispatcher)
            )
            await runtime.arun()
            action = context.get("action:refund:ORD-3")
            assert action is not None and action.data.status == "dispatched"
            assert calls == []
            assert len(ledger.attempts("ORD-3")) == 1

            # A terminal failed ledger intent is not silently re-sent.
            ledger.reserve_intent("ORD-4", payload={"order_id": "ORD-4"})
            ledger.settle_intent("ORD-4", status="failed")
            context4 = _context("ORD-4")
            runtime4 = (
                _flow().compile(validate=False).runtime(context4, dispatcher=dispatcher)
            )
            with pytest.raises(RuntimeError, match="failed in the ledger"):
                await runtime4.arun()
            failed_action = context4.get("action:refund:ORD-4")
            assert failed_action is not None
            assert failed_action.data.status == "failed"
            assert calls == []

    asyncio.run(scenario())


def test_ledger_outbox_dispatcher_custom_mapping_and_validation(
    tmp_path: Path,
) -> None:
    async def execute(context: Context, action: Artifact[PendingAction]) -> None:
        return None

    class PaymentPayload(BaseModel):
        order: str

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            dispatcher = LedgerOutboxDispatcher(
                ledger,
                execute,
                order_id_of=lambda action: action.data.payload["order"],
                kind_of=lambda action: "refund",
            )
            context = Context()
            action = context.create(
                PendingAction(
                    kind="payment.refund",
                    idempotency_key="payment:refund:ORD-5",
                    payload=PaymentPayload(order="ORD-5").model_dump(),
                )
            )
            await dispatcher(context, action)
            intent = ledger.get_intent("ORD-5", kind="refund")
            assert intent is not None
            assert intent.status is IntentStatus.SUCCEEDED
            assert intent.idempotency_key == "payment:refund:ORD-5"

            missing = context.create(
                PendingAction(
                    kind="refund",
                    idempotency_key="refund:missing",
                    payload={"amount": "1.00"},
                )
            )
            with pytest.raises(ValueError, match="payload needs.*order_id"):
                await LedgerOutboxDispatcher(ledger, execute).dispatch(context, missing)

            with pytest.raises(TypeError, match="execute must be callable"):
                LedgerOutboxDispatcher(ledger, None)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="lock_timeout must be > 0"):
                LedgerOutboxDispatcher(ledger, execute, lock_timeout=0)

    asyncio.run(scenario())


def test_ledger_outbox_dispatcher_unknown_outcome_receipt_and_reconcile(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    mode = {"unknown": True}

    async def execute(
        context: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome:
        calls.append(action.data.idempotency_key)
        if mode["unknown"]:
            mode["unknown"] = False
            return DispatchOutcome.unknown(
                "timeout after send",
                receipt={"provider_request_id": "req-1"},
            )
        return DispatchOutcome.delivered(receipt={"provider_refund_id": "re-ORD-9"})

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            context = _context("ORD-9")
            dispatcher = LedgerOutboxDispatcher(ledger, execute)
            runtime = (
                _flow().compile(validate=False).runtime(context, dispatcher=dispatcher)
            )
            with pytest.raises(DispatchUnknownError, match="timeout after send"):
                await runtime.arun()

            action = context.get("action:refund:ORD-9")
            assert action is not None
            assert action.data.status == "unknown"
            assert action.data.attempts == 1
            assert action.data.idempotency_key == "refund:ORD-9"
            assert action.data.receipt == {"provider_request_id": "req-1"}
            assert context.pending_actions() == []
            assert ledger.get_intent("ORD-9").status is IntentStatus.PENDING
            attempts = ledger.attempts("ORD-9")
            assert [attempt.status for attempt in attempts] == ["unknown"]
            assert attempts[0].receipt == {"provider_request_id": "req-1"}
            assert attempts[0].idempotency_key == "refund:ORD-9"
            assert calls == ["refund:ORD-9"]

            # Unknown outcomes are not auto-drained or blindly retried.
            assert await runtime.flush_pending_actions() == 0
            assert calls == ["refund:ORD-9"]
            with pytest.raises(ValueError, match="resolve_action"):
                context.retry_action(action.id)

            # The app reconciled with the provider: the effect was not applied,
            # so it explicitly re-arms the same intent key.
            resolved = context.resolve_action(action.id, status="pending")
            assert resolved is not None
            assert resolved.data.status == "pending"
            assert resolved.data.idempotency_key == "refund:ORD-9"
            assert resolved.data.receipt == {"provider_request_id": "req-1"}
            await runtime.flush_pending_actions()
            action = context.get("action:refund:ORD-9")
            assert action is not None
            assert action.data.status == "dispatched"
            assert action.data.receipt == {"provider_refund_id": "re-ORD-9"}
            assert ledger.get_intent("ORD-9").status is IntentStatus.SUCCEEDED
            assert [attempt.status for attempt in ledger.attempts("ORD-9")] == [
                "unknown",
                "succeeded",
            ]
            assert calls == ["refund:ORD-9", "refund:ORD-9"]

    asyncio.run(scenario())


def test_ledger_outbox_dispatcher_exception_is_unknown_without_receipt(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    async def execute(
        context: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome | None:
        calls.append(action.data.idempotency_key)
        raise RuntimeError("connection reset after request")

    async def scenario() -> None:
        with EffectLedger(tmp_path / "ledger.db") as ledger:
            context = _context("ORD-10")
            dispatcher = LedgerOutboxDispatcher(ledger, execute)
            runtime = (
                _flow().compile(validate=False).runtime(context, dispatcher=dispatcher)
            )
            with pytest.raises(RuntimeError, match="connection reset"):
                await runtime.arun()
            action = context.get("action:refund:ORD-10")
            assert action is not None
            assert action.data.status == "unknown"
            assert action.data.idempotency_key == "refund:ORD-10"
            assert action.data.receipt is None
            assert ledger.get_intent("ORD-10").status is IntentStatus.PENDING
            attempts = ledger.attempts("ORD-10")
            assert [attempt.status for attempt in attempts] == ["unknown"]
            assert "connection reset" in attempts[0].error
            assert calls == ["refund:ORD-10"]

    asyncio.run(scenario())
