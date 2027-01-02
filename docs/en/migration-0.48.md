# Migrating to reactifact 0.48.0

0.48 makes outbox outcomes explicit. This is a breaking change for dispatchers
that relied on every exception being recorded as `failed`, and for code that
called `retry_action()` on an uncertain action.

## 1. Dispatchers classify outcomes

The core outbox now distinguishes:

- `PendingAction.status == "dispatched"` — the effect was delivered;
- `"failed"` — the effect is known **not** to have been applied;
- `"unknown"` — the external outcome is uncertain (for example a timeout or a
  lost response after the request was sent).

A dispatcher may still return `None` for success. To classify explicitly, return
a `DispatchOutcome`:

```python
from reactifact import Artifact, Context, DispatchOutcome, PendingAction


async def dispatch(
    context: Context, action: Artifact[PendingAction]
) -> DispatchOutcome:
    try:
        result = await provider.send(
            action.data.payload,
            idempotency_key=action.data.idempotency_key,
        )
    except ProviderRejected as exc:  # proven: the request was not applied
        return DispatchOutcome.failed(str(exc))
    except TimeoutError as exc:  # unknown: it may have been applied
        return DispatchOutcome.unknown(str(exc))
    return DispatchOutcome.delivered(receipt={"provider_id": result.id})
```

`DispatchOutcome.failed(...)` records `failed` and raises
`DispatchFailedError`; `DispatchOutcome.unknown(...)` records `unknown` and
raises `DispatchUnknownError`. Any unclassified exception is now treated as
`unknown` and still propagates with its original type. Use
`DispatchOutcome.failed(...)` when the adapter can prove the remote did not
apply the effect.

If your dispatcher only raises exceptions for local/proven failures, replace
those raises with `return DispatchOutcome.failed(...)`. If it throws network
timeouts or connection resets, keeping the raise is correct: the action becomes
`unknown` instead of being retried blindly.

## 2. Unknown outcomes require explicit reconciliation

`unknown` actions are excluded from `pending_actions()`, are not drained by
`Runtime.arun()` or `flush_pending_actions()`, and `retry_action()` raises
`ValueError`. Inspect the remote system, then settle the action explicitly:

```python
from reactifact import Context

# Provider confirmed the effect was applied.
context.resolve_action(action.id, status="dispatched", receipt={"provider_id": "evt-1"})

# Provider confirmed it was not applied; re-arm the same intent to retry.
context.resolve_action(action.id, status="pending")

# Or mark it terminally failed.
context.resolve_action(action.id, status="failed", error="provider confirmed no effect")
```

The original `idempotency_key` is never rewritten. `PendingAction.receipt`
retains the provider receipt supplied by the dispatcher or reconciliation.

## 3. Ledger receipts and attempt status

`EffectAttempt.status` gains `"unknown"`, and attempts retain `receipt`. If you
use `PostgresEffectLedger`, run `apply_migrations()` (or
`apply_postgres_ledger_migrations`) to apply migration `0002_attempt_outcomes`
and add `receipt_json`. The SQLite `EffectLedger` adopts the column
automatically when opening an existing database.

`LedgerOutboxDispatcher` maps the same outcomes into ledger attempts:
delivered settles the intent `succeeded`, proven failure records a `failed`
attempt, and an exception or `DispatchOutcome.unknown(...)` records an
`unknown` attempt while leaving the intent `pending`. A terminal `failed`
ledger intent now returns a failed `DispatchOutcome` (the runtime raises
`DispatchFailedError`) instead of raising a bare `RuntimeError`.

## 4. Replay summary and CLI

`replay_summary(context)` adds `unknown_actions`, and
`reactifact replay` prints an `unknown` count alongside `dispatched`, `pending`
and `failed`. State replay still never re-sends outbox actions.
