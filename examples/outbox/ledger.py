"""Outbox + business-key ledger demo: one refund, even across failures/crashes.

This is the optional production companion to the plain outbox demo: the runtime
still drains committed `PendingAction`s at-least-once, while
`LedgerOutboxDispatcher` records the business-key intent and attempts in an
`EffectLedger` (SQLite here; `PostgresEffectLedger` is a drop-in with the same
API) and skips redelivery once the ledger intent is already settled.

Run:  .venv/bin/python -m examples.outbox.ledger
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pydantic import BaseModel
from reactifact import (
    Artifact,
    Context,
    DispatchOutcome,
    Flow,
    Outbox,
    RuntimeResources,
)
from reactifact.recipes import EffectLedger, LedgerOutboxDispatcher

from examples.outbox.models import Order, Receipt


class RefundRequest(BaseModel):
    order_id: str
    amount: float


async def request_refund(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[RefundRequest]]:
    oid = order.data.id
    return (
        Artifact(
            Receipt(order_id=oid, text=f"refund requested for order {oid}"),
            id=f"receipt:{oid}",
        ),
        Outbox(
            RefundRequest(order_id=oid, amount=order.data.total),
            kind="refund",
            idempotency_key=f"refund:{oid}",
        ),
    )


FLOW = Flow("outbox-ledger")
_order = FLOW.input(Order)
FLOW.output(FLOW.node(request_refund, inputs={"order": _order}, name="request_refund"))
APP = FLOW.compile()


class FakeProvider:
    """Fake external refund provider; can fail the first N calls."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.calls: list[tuple[str, str]] = []

    async def refund(
        self,
        *,
        order_id: str,
        amount: float,
        idempotency_key: str,
    ) -> DispatchOutcome:
        self.calls.append((order_id, idempotency_key))
        if self.fail_times > 0:
            self.fail_times -= 1
            return DispatchOutcome.failed("refund provider temporarily unavailable")
        return DispatchOutcome.delivered(
            receipt={"provider_refund_id": f"re_{order_id}"}
        )


def _make_order(order_id: str, total: float = 89.0) -> Order:
    return Order(id=order_id, customer="ada@example.com", total=total)


async def happy_path() -> dict[str, Any]:
    provider = FakeProvider()
    ledger = EffectLedger(":memory:")
    try:
        context = Context(resources=RuntimeResources())
        context.create(_make_order("ORD-7001"), id="order:ORD-7001")

        async def execute(ctx: Context, action: Artifact[Any]) -> DispatchOutcome:
            return await provider.refund(
                order_id=str(action.data.payload["order_id"]),
                amount=float(action.data.payload["amount"]),
                idempotency_key=action.data.idempotency_key,
            )

        dispatcher = LedgerOutboxDispatcher(ledger, execute)
        await APP.runtime(context, dispatcher=dispatcher).arun()
        action = context.get("action:refund:ORD-7001")
        intent = ledger.get_intent("ORD-7001")
        attempts = ledger.attempts("ORD-7001")
        return {
            "action_status": action.data.status if action is not None else "",
            "intent_status": intent.status.value if intent is not None else "",
            "attempts": [attempt.status for attempt in attempts],
            "calls": len(provider.calls),
        }
    finally:
        ledger.close()


async def failure_then_retry() -> dict[str, Any]:
    provider = FakeProvider(fail_times=1)
    ledger = EffectLedger(":memory:")
    try:
        context = Context(resources=RuntimeResources())
        context.create(_make_order("ORD-7002"), id="order:ORD-7002")

        async def execute(ctx: Context, action: Artifact[Any]) -> DispatchOutcome:
            return await provider.refund(
                order_id=str(action.data.payload["order_id"]),
                amount=float(action.data.payload["amount"]),
                idempotency_key=action.data.idempotency_key,
            )

        dispatcher = LedgerOutboxDispatcher(ledger, execute)
        runtime = APP.runtime(context, dispatcher=dispatcher)
        raised = ""
        try:
            await runtime.arun()
        except RuntimeError as exc:
            raised = str(exc)
        action = context.get("action:refund:ORD-7002")
        failed_status = action.data.status if action is not None else ""
        failed_intent = ledger.get_intent("ORD-7002")
        failed_attempts = [attempt.status for attempt in ledger.attempts("ORD-7002")]
        if action is not None:
            context.retry_action(action.id)
        await runtime.flush_pending_actions()
        action = context.get("action:refund:ORD-7002")
        settled = ledger.get_intent("ORD-7002")
        attempts = [attempt.status for attempt in ledger.attempts("ORD-7002")]
        return {
            "raised": raised,
            "failed_action_status": failed_status,
            "failed_intent_status": (
                failed_intent.status.value if failed_intent is not None else ""
            ),
            "failed_attempts": failed_attempts,
            "action_status": action.data.status if action is not None else "",
            "intent_status": settled.status.value if settled is not None else "",
            "attempts": attempts,
            "calls": len(provider.calls),
        }
    finally:
        ledger.close()


async def settled_redelivery() -> dict[str, Any]:
    provider = FakeProvider()
    ledger = EffectLedger(":memory:")
    try:
        # Simulate a crash after the external refund succeeded and the ledger
        # settled, before the outbox action was marked dispatched.
        ledger.reserve_intent(
            "ORD-7003", kind="refund", payload={"order_id": "ORD-7003"}
        )
        attempt = ledger.start_attempt("ORD-7003", kind="refund")
        ledger.finish_attempt(attempt.attempt_id, status="succeeded")
        ledger.settle_intent("ORD-7003", kind="refund", status="succeeded")

        context = Context(resources=RuntimeResources())
        context.create(_make_order("ORD-7003"), id="order:ORD-7003")

        async def execute(ctx: Context, action: Artifact[Any]) -> DispatchOutcome:
            return await provider.refund(
                order_id=str(action.data.payload["order_id"]),
                amount=float(action.data.payload["amount"]),
                idempotency_key=action.data.idempotency_key,
            )

        dispatcher = LedgerOutboxDispatcher(ledger, execute)
        await APP.runtime(context, dispatcher=dispatcher).arun()
        action = context.get("action:refund:ORD-7003")
        return {
            "action_status": action.data.status if action is not None else "",
            "calls": len(provider.calls),
            "attempts": len(ledger.attempts("ORD-7003")),
        }
    finally:
        ledger.close()


async def main() -> None:
    print("outbox + EffectLedger — durable business-key dispatch\n")

    happy = await happy_path()
    assert happy == {
        "action_status": "dispatched",
        "intent_status": "succeeded",
        "attempts": ["succeeded"],
        "calls": 1,
    }
    print("1. commit -> ledger-backed dispatch")
    print(
        f"   action={happy['action_status']} intent={happy['intent_status']} "
        f"attempts={happy['attempts']} calls={happy['calls']}"
    )
    print("   [confirmed] one external call and a settled business-key intent.\n")

    retry = await failure_then_retry()
    assert retry["failed_action_status"] == "failed"
    assert retry["failed_intent_status"] == "pending"
    assert retry["failed_attempts"] == ["failed"]
    assert retry["action_status"] == "dispatched"
    assert retry["intent_status"] == "succeeded"
    assert retry["attempts"] == ["failed", "succeeded"]
    assert retry["calls"] == 2
    print("2. provider failure -> retry")
    print(
        f"   raised={retry['raised']!r} failed_intent={retry['failed_intent_status']} "
        f"attempts={retry['attempts']} calls={retry['calls']}"
    )
    print(
        "   [confirmed] failed attempt recorded, intent stays pending, retry settles.\n"
    )

    skipped = await settled_redelivery()
    assert skipped == {"action_status": "dispatched", "calls": 0, "attempts": 1}
    print("3. crash after effect -> redelivery")
    print(
        f"   action={skipped['action_status']} external_calls={skipped['calls']} "
        f"ledger_attempts={skipped['attempts']}"
    )
    print(
        "   [confirmed] a settled ledger intent skips the external call; "
        "outbox marks the action dispatched.\n"
    )
    print("Swap EffectLedger for PostgresEffectLedger(dsn) behind the same dispatcher")


if __name__ == "__main__":
    asyncio.run(main())
