# outbox — one intent, one send

A tiny order pipeline that makes one point concretely, by count: **an external
side effect is recorded as state first and performed after the commit — so a
replay, a retry, or two merged branches can reconstruct the decision without
repeating the action.**

No LLM anywhere: deterministic by design, so the claim is a number in the
output, not a promise in prose. `PendingAction.status` plus the fake `SentLog`
are the proof.

## Run

```bash
.venv/bin/python -m examples.outbox.main
```

## Ledger-backed dispatcher (business-key production companion)

The plain demo's `SentLog` is an in-memory fake. `examples/outbox/ledger.py`
shows the optional production recipe without changing the core outbox:

```bash
.venv/bin/python -m examples.outbox.ledger
```

`LedgerOutboxDispatcher(ledger, execute)` wraps the existing dispatcher
signature with `EffectLedger` (or `PostgresEffectLedger` — same API): it
reserves the business-key intent by `payload["order_id"]`/action kind, starts
an attempt before the external call, settles on success with an optional
receipt, records a proven `failed` attempt or an `unknown` attempt on an
unclassified exception, and leaves the intent pending for `retry_action`/
`resolve_action` or `reconcile_pending`. A redelivered action whose ledger
intent is already `succeeded` skips the external call and lets the runtime mark
the `PendingAction` dispatched (crash-after-effect window). See
[recipes → `LedgerOutboxDispatcher`](../../docs/en/recipes.md).

```text
1. commit -> dispatch
   the step wrote a PendingAction; the dispatcher sent after the commit.
   sent=['notify:42'] action.status=dispatched
   [confirmed] the step did no I/O itself; exactly one send.

2. re-derivation (a later edit re-runs the step)
   first run sent 1; the re-run sent 0.
   [confirmed] stable key -> the re-run created no new intent.

3. same generation (two producers, one event)
   producers=2 intents=1 sent=1
   [confirmed] the outbox deduped at drain; one delivery.

4. two merged branches (the same intent on both forks)
   branches=2 intents-after-merge=1 sent=1 pending-after-flush=0
   [confirmed] merge kept dispatch bookkeeping; external key gave one send.

5. replay (reconstruct state, do not act again)
   sent before replay=1 after replay=1
   replayed state: dispatched=1 pending=0
   [confirmed] replay rebuilt the answer without re-sending anything.

6. failure -> retry (a failed dispatch is state, not a lost effect)
   first dispatch raised 'smtp temporarily unavailable'; status was 'failed'
   after retry_action + flush: status=dispatched sent=['notify:55']
   [confirmed] the failure stayed visible and retry delivered exactly once.

7. app-owned retry (a wrapper around the dispatcher)
   a transient outage absorbed by the wrapper; status=dispatched attempts=0 sent=['notify:77']
   [confirmed] backoff/retry lived in the app; the runtime saw one clean outcome.
```

## The split in one node

```python
async def process_order(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[NotifyPayload]]:
    return (
        Artifact(
            Receipt(order_id=order.data.id, text=f"order {order.data.id} confirmed"),
            id=f"receipt:{order.data.id}",
        ),
        Outbox(
            NotifyPayload(
                to=order.data.customer,
                order=order.data.id,
                total=order.data.total,
            ),
            kind="notify",
            idempotency_key=f"notify:{order.data.id}",
        ),
    )
```

The `Artifact[Receipt]` creates the receipt and `Outbox[NotifyPayload]` commits
the `PendingAction` intent in the same patch. The runtime performs the intent
after the commit, exactly once per id:

```python
FLOW = Flow(name="outbox")
order = FLOW.input(Order)
FLOW.node(process_order, inputs={"order": order}, name="process_order")
app = FLOW.compile(validate=False)
await app.runtime(context, dispatcher=dispatch).arun()
```

The step never touches the network. That is the whole trick: `key` is derived
from the order, not from a counter or a timestamp, so re-deriving it cannot
produce a second intent — and the runtime drains whatever was *actually
committed*, not whatever a step tried to send.

## Why the obvious alternatives fail

- **Send inside the step.** A retry (resume is at-least-once) or a crashed
  generation re-runs the step and sends again; replay cannot reconstruct
  without re-sending.
- **Guard with `effects.create_once` only.** The guard is resolved at commit,
  but two producers in one generation run against the same pre-commit snapshot
  — both see "not created yet", both would send. The outbox dedupes *at drain*,
  after commit, so it sees one intent (case 3).
- **Rely on merge to dedupe.** Merge is three-way over *state*, and dispatch
  bookkeeping (`status`/`dispatched_at`) is not part of the intent, so the same
  action on two forks converges instead of raising `MergeConflict` (case 4) —
  but merge itself never dispatches: `flush_pending_actions()` is how a merged,
  undispatched action gets sent.

## Honest caveat

Delivery is still **at-least-once**, not exactly-once: a crash between the real
send and the `dispatched` commit re-runs the dispatch. That is why the demo
passes `idempotency_key` to the fake external system, which keeps its own
`SentLog` guard — the same contract a real email/webhook API must honor. The
framework cannot make the *I/O* exactly-once; it makes the *intent* replay-safe.

Outcomes are explicit: the fake dispatcher returns `DispatchOutcome.failed(...)`
for case 6 (a proven non-effect), while any unclassified exception or
`DispatchOutcome.unknown(...)` records `unknown` with an optional receipt and is
never retried automatically — reconcile it and call
`context.resolve_action(...)`. The original `idempotency_key` is retained in
every state.

Two things stay with the application (the runtime deliberately does not own
them): a **periodic drain** (`flush_pending_actions()` on startup and on a timer,
so an action committed just before a crash is not stranded) and the **retry
policy** — case 7 wraps the dispatcher with `with_retries(...)`;
`on_dispatch_error`, `retry_action(id)` and `resolve_action(...)` are the
runtime-level hooks. See
[durability → Outbox in production](../../docs/en/durability.md#outbox-in-production).

## Structure

```text
outbox/
├── models.py       # Order (input) + Receipt (committed state)
├── agents/order.py # records the intent via Outbox — never does the I/O
├── agents/__init__.py # FLOW + DUPLICATE_FLOW (same-generation duplicate)
├── dispatcher.py   # the fake external world: SentLog + idempotent dispatcher
├── ledger.py       # optional LedgerOutboxDispatcher + EffectLedger demo
└── main.py         # seven cases
```

## See also

`examples/forklab` is the branch/merge half of this story: two strategies on
their own forks, reconciled with a three-way `merge()`. This example shows the
outbound-effect half — the same merge, but the thing that merges is an action
that must fire exactly once. `docs/en/patterns.md#outbox-external-side-effects`
has the recipe; `docs/en/durability.md` states the at-least-once contract.
