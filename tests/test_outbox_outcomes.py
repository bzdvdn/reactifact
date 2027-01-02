"""Core outbox outcomes: delivered vs proven failure vs unknown external state."""

from __future__ import annotations

import asyncio

import pytest
from reactifact import (
    Artifact,
    Context,
    DispatchFailedError,
    DispatchOutcome,
    DispatchUnknownError,
    PendingAction,
    RuntimeResources,
)
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.replay import replay_context, replay_summary
from reactifact.runtime import Runtime
from reactifact.session import SessionStore


def _context(oid: str = "1") -> tuple[Context, str]:
    context = Context(resources=RuntimeResources())
    action = context.create(
        PendingAction(
            kind="notify",
            idempotency_key=f"notify:{oid}",
            payload={"order_id": oid},
        ),
        id=f"action:notify:{oid}",
    )
    return context, action.id


def test_delivered_outcome_retains_provider_receipt() -> None:
    context, action_id = _context()
    calls: list[str] = []

    async def dispatch(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome:
        calls.append(action.data.idempotency_key)
        return DispatchOutcome.delivered(
            receipt={
                "provider_id": "evt-1",
                "idempotency_key": action.data.idempotency_key,
            }
        )

    runtime = Runtime(context, dispatcher=dispatch)
    assert asyncio.run(runtime.flush_pending_actions()) == 1
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "dispatched"
    assert action.data.attempts == 0
    assert action.data.error is None
    assert action.data.idempotency_key == "notify:1"
    assert action.data.receipt == {
        "provider_id": "evt-1",
        "idempotency_key": "notify:1",
    }
    assert calls == ["notify:1"]
    assert context.pending_actions() == []


def test_proven_failure_marks_failed_and_retry_action_rearms() -> None:
    context, action_id = _context("2")
    calls: list[str] = []
    outcomes: list[object] = [
        DispatchOutcome.failed("remote rejected request", receipt={"code": 422}),
        None,
    ]
    hook_errors: list[BaseException] = []

    async def dispatch(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome | None:
        calls.append(action.data.idempotency_key)
        outcome = outcomes.pop(0)
        assert outcome is None or isinstance(outcome, DispatchOutcome)
        return outcome

    def on_error(action: Artifact[PendingAction], exc: BaseException) -> None:
        hook_errors.append(exc)

    runtime = Runtime(context, dispatcher=dispatch, on_dispatch_error=on_error)
    with pytest.raises(DispatchFailedError, match="remote rejected request"):
        asyncio.run(runtime.flush_pending_actions())
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "failed"
    assert action.data.attempts == 1
    assert action.data.error == "remote rejected request"
    assert action.data.receipt == {"code": 422}
    assert action.data.idempotency_key == "notify:2"
    assert len(hook_errors) == 1 and isinstance(hook_errors[0], DispatchFailedError)
    assert context.pending_actions() == []

    retried = context.retry_action(action_id)
    assert retried is not None and retried.data.status == "pending"
    assert asyncio.run(runtime.flush_pending_actions()) == 1
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "dispatched"
    assert action.data.attempts == 0
    assert action.data.idempotency_key == "notify:2"
    assert action.data.receipt == {"code": 422}  # retained until replaced
    assert calls == ["notify:2", "notify:2"]


def test_unknown_outcome_is_not_auto_retried_and_resolve_is_explicit() -> None:
    context, action_id = _context("3")
    calls: list[str] = []
    mode = {"unknown": True}
    hook_errors: list[BaseException] = []

    async def dispatch(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome:
        calls.append(action.data.idempotency_key)
        if mode["unknown"]:
            mode["unknown"] = False
            return DispatchOutcome.unknown(
                "response lost after send",
                receipt={"request_id": "req-3"},
            )
        return DispatchOutcome.delivered(receipt={"provider_id": "evt-3"})

    def on_error(action: Artifact[PendingAction], exc: BaseException) -> None:
        hook_errors.append(exc)

    runtime = Runtime(context, dispatcher=dispatch, on_dispatch_error=on_error)
    with pytest.raises(DispatchUnknownError, match="response lost after send"):
        asyncio.run(runtime.flush_pending_actions())
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "unknown"
    assert action.data.attempts == 1
    assert action.data.error == "response lost after send"
    assert action.data.receipt == {"request_id": "req-3"}
    assert action.data.idempotency_key == "notify:3"
    assert len(hook_errors) == 1 and isinstance(hook_errors[0], DispatchUnknownError)
    assert context.pending_actions() == []
    with pytest.raises(ValueError, match="resolve_action"):
        context.retry_action(action_id)

    # A normal flush/drain does not pick the unknown action up again.
    assert asyncio.run(runtime.flush_pending_actions()) == 0
    assert calls == ["notify:3"]

    # App-owned reconciliation: provider confirmed no effect -> explicit re-arm.
    resolved = context.resolve_action(action_id, status="pending")
    assert resolved is not None and resolved.data.status == "pending"
    assert resolved.data.receipt == {"request_id": "req-3"}
    assert asyncio.run(runtime.flush_pending_actions()) == 1
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "dispatched"
    assert action.data.receipt == {"provider_id": "evt-3"}
    assert calls == ["notify:3", "notify:3"]


def test_unknown_can_be_resolved_to_dispatched_or_failed() -> None:
    context, action_id = _context("4")

    async def dispatch(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome:
        return DispatchOutcome.unknown("timeout")

    runtime = Runtime(context, dispatcher=dispatch)
    with pytest.raises(DispatchUnknownError):
        asyncio.run(runtime.flush_pending_actions())
    resolved = context.resolve_action(
        action_id,
        status="dispatched",
        receipt={"provider_id": "evt-4"},
    )
    assert resolved is not None
    assert resolved.data.status == "dispatched"
    assert resolved.data.receipt == {"provider_id": "evt-4"}
    with pytest.raises(ValueError, match="not 'unknown'"):
        context.resolve_action(action_id, status="pending")

    context2, action2 = _context("5")

    async def dispatch2(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome:
        return DispatchOutcome.unknown("timeout")

    runtime2 = Runtime(context2, dispatcher=dispatch2)
    with pytest.raises(DispatchUnknownError):
        asyncio.run(runtime2.flush_pending_actions())
    failed = context2.resolve_action(action2, status="failed", error="provider says no")
    assert failed is not None
    assert failed.data.status == "failed"
    assert failed.data.error == "provider says no"
    retried = context2.retry_action(action2)
    assert retried is not None and retried.data.status == "pending"


def test_unclassified_exception_is_unknown_and_re_raises_original() -> None:
    context, action_id = _context("6")
    hook_errors: list[BaseException] = []
    calls = 0

    async def dispatch(
        ctx: Context, action: Artifact[PendingAction]
    ) -> DispatchOutcome | None:
        nonlocal calls
        calls += 1
        raise TimeoutError("read timed out")

    def on_error(action: Artifact[PendingAction], exc: BaseException) -> None:
        hook_errors.append(exc)

    runtime = Runtime(context, dispatcher=dispatch, on_dispatch_error=on_error)
    with pytest.raises(TimeoutError, match="read timed out"):
        asyncio.run(runtime.flush_pending_actions())
    action = context.get(action_id)
    assert action is not None
    assert action.data.status == "unknown"
    assert action.data.attempts == 1
    assert "TimeoutError" in (action.data.error or "")
    assert action.data.receipt is None
    assert len(hook_errors) == 1 and isinstance(hook_errors[0], TimeoutError)
    assert asyncio.run(runtime.flush_pending_actions()) == 0
    assert calls == 1


def test_unknown_and_receipt_survive_session_replay() -> None:
    async def scenario() -> None:
        store = SessionStore(InMemoryKVBackend())
        session = await store.open("outbox-session", resources=RuntimeResources())
        action = session.context.create(
            PendingAction(
                kind="deliver",
                idempotency_key="deliver:42",
                payload={"report": "A"},
            ),
            id="action:deliver:42",
        )
        calls: list[str] = []

        async def dispatch(
            ctx: Context, item: Artifact[PendingAction]
        ) -> DispatchOutcome:
            calls.append(item.data.idempotency_key)
            return DispatchOutcome.unknown(
                "remote received report but response lost",
                receipt={"remote_request_id": "R-42"},
            )

        runtime = Runtime(
            session.context,
            session=session,
            dispatcher=dispatch,
        )
        with pytest.raises(DispatchUnknownError):
            await runtime.flush_pending_actions()
        assert calls == ["deliver:42"]

        replayed = await replay_context(store, "outbox-session")
        action = replayed.get(action.id)
        assert action is not None
        assert action.data.status == "unknown"
        assert action.data.idempotency_key == "deliver:42"
        assert action.data.receipt == {"remote_request_id": "R-42"}
        assert action.data.payload == {"report": "A"}
        summary = replay_summary(replayed)
        assert summary["unknown_actions"] == 1
        assert summary["pending_actions"] == 0
        assert summary["failed_actions"] == 0
        assert calls == ["deliver:42"]

    asyncio.run(scenario())
