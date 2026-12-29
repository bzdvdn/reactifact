"""Outbox dispatcher backed by the business-key effect ledger.

The core outbox (`Outbox` → `PendingAction` → `Runtime(dispatcher=...)`) is
already replay/retry safe inside one `Context`: intents are committed state and
carry a stable `idempotency_key`. `EffectLedger` is its important but optional
production companion for business-critical effects such as refunds or
payments:

- the outbox is per-context/session at-least-once delivery; the ledger adds a
  shared business-key record (`order_id`, kind) with immutable identity,
  separate attempt rows and advisory/busy locks across workers;
- before the external call the dispatcher reserves the ledger intent and starts
  an attempt; a successful call settles the intent, a failed attempt is logged
  and the intent stays pending for retry or explicit reconciliation;
- if a crash happens after the effect succeeded but before the outbox marked
  `PendingAction` as `dispatched`, redelivery sees the settled ledger intent and
  skips the external call instead of relying only on the downstream
  idempotency key.

The runtime still owns the drain, retry/backoff policy and `PendingAction`
bookkeeping; this recipe only composes existing pieces.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from typing import Any

from ..artifacts import Artifact
from ..context import Context
from ..interrupt import PendingAction
from ..logging import get_logger
from .effect_ledger import (
    EffectLedger,
    EffectOperationLocked,
    IntentStatus,
    PostgresEffectLedger,
)

logger = get_logger(__name__)

OutboxHandler = Callable[[Context, Artifact[PendingAction]], Any]
OrderIdOf = Callable[[Artifact[PendingAction]], str]
KindOf = Callable[[Artifact[PendingAction]], str]


class LedgerOutboxDispatcher:
    """Async outbox dispatcher that records each effect in an effect ledger.

    ``LedgerOutboxDispatcher(ledger, execute)`` matches the runtime's
    ``dispatcher`` signature (call the instance or pass ``.dispatch``). It
    derives the business ``order_id`` from ``payload["order_id"]`` by default
    (override with ``order_id_of=``) and uses ``action.data.kind`` as the ledger
    kind (override with ``kind_of=``). The action's ``idempotency_key`` is
    stored on the ledger intent and passed to ``execute`` unchanged.

    ``execute(context, action)`` performs the real external call; it may be
    sync or async. Returning normally marks the ledger attempt and intent
    ``succeeded``; raising records a failed attempt, leaves the intent
    ``pending`` for a retry or `reconcile_pending`, and re-raises so the
    runtime marks the `PendingAction` failed. A redelivered action whose ledger
    intent is already ``succeeded``/``compensated`` is skipped (the runtime
    marks it dispatched); a terminal ``failed`` intent raises instead of
    silently re-sending.
    """

    def __init__(
        self,
        ledger: EffectLedger | PostgresEffectLedger,
        execute: OutboxHandler,
        *,
        order_id_of: OrderIdOf | None = None,
        kind_of: KindOf | None = None,
        lock_timeout: float = 3.0,
    ) -> None:
        if not callable(execute):
            raise TypeError("LedgerOutboxDispatcher: execute must be callable")
        if lock_timeout <= 0:
            raise ValueError("LedgerOutboxDispatcher: lock_timeout must be > 0")
        self.ledger = ledger
        self.execute = execute
        self.order_id_of = order_id_of or self._default_order_id
        self.kind_of = kind_of or self._default_kind
        self.lock_timeout = lock_timeout

    @staticmethod
    def _default_order_id(action: Artifact[PendingAction]) -> str:
        value = action.data.payload.get("order_id")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                "LedgerOutboxDispatcher: PendingAction payload needs a non-empty "
                "string 'order_id' (or pass order_id_of=...)"
            )
        return value.strip()

    @staticmethod
    def _default_kind(action: Artifact[PendingAction]) -> str:
        kind = action.data.kind
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(
                "LedgerOutboxDispatcher: PendingAction kind must be non-empty"
            )
        return kind.strip()

    async def dispatch(
        self,
        context: Context,
        action: Artifact[PendingAction],
    ) -> None:
        data = action.data
        raw_order_id = self.order_id_of(action)
        raw_kind = self.kind_of(action)
        if not isinstance(raw_order_id, str) or not raw_order_id.strip():
            raise ValueError("LedgerOutboxDispatcher: order_id must be non-empty")
        if not isinstance(raw_kind, str) or not raw_kind.strip():
            raise ValueError("LedgerOutboxDispatcher: ledger kind must be non-empty")
        order_id = raw_order_id.strip()
        kind = raw_kind.strip()
        idempotency_key = data.idempotency_key or None

        intent, created = await asyncio.to_thread(
            self.ledger.reserve_intent,
            order_id,
            kind=kind,
            payload=dict(data.payload),
            idempotency_key=idempotency_key,
            lock_timeout=self.lock_timeout,
        )
        if not created:
            if intent.status in (IntentStatus.SUCCEEDED, IntentStatus.COMPENSATED):
                return
            if intent.status is IntentStatus.FAILED:
                raise RuntimeError(
                    f"effect intent {order_id!r} ({kind}) is failed in the ledger; "
                    "reconcile or compensate it explicitly instead of re-sending"
                )

        try:
            attempt = await asyncio.to_thread(
                self.ledger.start_attempt,
                order_id,
                kind=kind,
                idempotency_key=idempotency_key,
                lock_timeout=self.lock_timeout,
            )
        except EffectOperationLocked:
            # Another worker settled the same business key between reserve and
            # start; treat an already-succeeded/compensated intent as delivered.
            refreshed = await asyncio.to_thread(
                self.ledger.get_intent, order_id, kind=kind
            )
            if refreshed is not None and refreshed.status in (
                IntentStatus.SUCCEEDED,
                IntentStatus.COMPENSATED,
            ):
                return
            raise

        try:
            result = self.execute(context, action)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            try:
                await asyncio.to_thread(
                    self.ledger.finish_attempt,
                    attempt.attempt_id,
                    status="failed",
                    error=error,
                    lock_timeout=self.lock_timeout,
                )
            except Exception as record_exc:  # noqa: BLE001 — preserve the real error
                logger.warning(
                    "failed to record failed effect attempt",
                    extra={
                        "order_id": order_id,
                        "kind": kind,
                        "attempt_id": attempt.attempt_id,
                        "error": repr(record_exc),
                    },
                )
            raise

        await asyncio.to_thread(
            self.ledger.finish_attempt,
            attempt.attempt_id,
            status="succeeded",
            lock_timeout=self.lock_timeout,
        )
        await asyncio.to_thread(
            self.ledger.settle_intent,
            order_id,
            kind=kind,
            status="succeeded",
            lock_timeout=self.lock_timeout,
        )

    async def __call__(
        self,
        context: Context,
        action: Artifact[PendingAction],
    ) -> None:
        await self.dispatch(context, action)


__all__ = ["LedgerOutboxDispatcher"]
