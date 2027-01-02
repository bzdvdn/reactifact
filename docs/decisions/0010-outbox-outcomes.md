# ADR-0010: Outbox outcomes distinguish proven failure from unknown external effects

- **Status:** Accepted
- **Date:** 2027-01-02
- **Related:** ADR-0005, [Durability & resume](../en/durability.md), [Patterns](../en/patterns.md)

## Context

An outbox intent commits before any external I/O. Once a dispatcher sends a
request, a raised exception does not prove the remote system did not apply the
effect: a timeout or a lost response can arrive after the remote committed it.
Treating every exception as `failed` makes the two cases indistinguishable and
lets a retry duplicate the effect when the downstream system cannot deduplicate.

The core outbox is part of the 1.0 Core tier, while the business-key effect
ledger is an optional recipe. The outcome vocabulary therefore has to be stable
in core before the helper layer grows around it.

## Decision

`PendingAction.status` has four states: `pending`, `dispatched`, `failed` and
`unknown`. A dispatcher returns `None` (delivered) or a `DispatchOutcome`:

- delivered → `dispatched`, optionally with a provider `receipt`;
- proven failure → `failed`, optionally with an error and receipt;
- unknown external outcome → `unknown`, optionally with an error and receipt.

An unclassified exception is recorded as `unknown`, because the runtime cannot
prove that the remote side effect did not happen. `unknown` actions are not
drained or retried automatically, and `retry_action` refuses them. The
application reconciles the external state and calls `Context.resolve_action`
to settle it as `dispatched`, `failed` or an explicit `pending` re-arm. The
original `idempotency_key` and any receipt are retained on the action.

The core owns only states, transitions, persistence and replay-safe
bookkeeping. Retry/backoff, leases, locking, delivery guarantees and
reconciliation policy remain application-owned or in optional recipes such as
`EffectLedger` and `LedgerOutboxDispatcher`, which mirror the same outcome
vocabulary in attempt records and retain receipts.

## Consequences

- Replay still reconstructs state without dispatching or re-sending.
- A lost response no longer causes a blind duplicate send; it surfaces as an
  unresolved state that an operator or reconciler must settle.
- Existing dispatchers that raise for expected local failures should return
  `DispatchOutcome.failed(...)` when the failure is proven, or accept the
  conservative `unknown` classification and reconcile.
- The runtime remains single-process and is not a distributed queue
  (ADR-0005 unchanged).

## Alternatives considered

- **Keep exception = failed, add unknown only to the ledger.** Rejected: the
  core state machine would still conflate the two outcomes and would leak an
  important safety distinction into an optional recipe.
- **Add leases, retries and a relay to core.** Rejected: that turns a local
  runtime into a delivery service and expands the operational surface beyond
  the library boundary.
- **Infer unknown only for network exceptions.** Rejected: only the adapter
  knows whether a request left the process and whether the remote applied it;
  an explicit outcome contract is reliable, heuristics are not.
