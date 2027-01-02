# Stable ids with `ArtifactKey`

`ArtifactKey` is a named id scheme for one artifact type. It replaces ad-hoc
`f"answer:{qid}"` strings that drift between a guard, a write and a cleanup.

```python
from pydantic import BaseModel
from reactifact import ArtifactKey


class Answer(BaseModel):
    query_id: str
    text: str


AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
assert AnswerKey("q-42") == "answer:q-42"
```

The prefix is explicit, not the model class name, so renaming/moving a pydantic
model does not invalidate persisted sessions.

## Constructing a key

| Form | Use |
| --- | --- |
| `ArtifactKey(Answer, prefix="answer", field="query_id")` | derive from a model field |
| `ArtifactKey(Answer, prefix="answer", id_of=lambda a: ...)` | custom derivation from the triggering artifact |
| `ArtifactKey(Digest, prefix="digest")` | singleton id (the prefix itself) |

`field=` and `id_of=` are mutually exclusive. `key(value)` builds
`"<prefix>:<value>"`; `str(key)` is the prefix; `key.from_artifact(artifact)`
returns the derived id (or `None` when the field is missing).

## Writing with the same id

Use the bound string in a typed Flow node when you return an explicit
`Artifact`:

```python
# not-run: illustrative — Question/Answer are your models
from reactifact import Artifact, ArtifactKey

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")


async def answer(question: Question) -> Artifact[Answer] | None:
    return Artifact(
        Answer(query_id=question.id, text="..."),
        id=AnswerKey(question.id),
    )
```

For idempotency, check the target id before returning (or use an
`ArtifactKey.from_artifact(...)` derived branch in the node):

```python
# not-run: illustrative
async def answer(context, question: Question) -> Artifact[Answer] | None:
    artifact_id = AnswerKey(question.id)
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Answer(query_id=question.id, text="..."), id=artifact_id)
```

## Filters and cleanup

`ArtifactKey` can derive a stable id from a triggering artifact for custom
ports, and cleanup builders accept scratch keys:

```python
# not-run: illustrative
from reactifact import ArtifactKey
from reactifact.recipes.cleanup import add_keyed_cleanup

IntentKey = ArtifactKey(Intent, prefix="intent", field="query_id")
ContextKey = ArtifactKey(DialogueContext, prefix="context", field="query_id")

add_keyed_cleanup(
    flow,
    source=terminal_port,
    scratch_keys=[IntentKey, ContextKey],
)
```

`add_seed_request` accepts an `ArtifactKey` as `id`, so per-request data gets
the same stable address.

## External side effects: business-keyed `EffectLedger`

Artifact idempotency guards what enters the `Context`; an external refund/payment
is different. Use `reactifact.recipes.EffectLedger` rather than deriving an
idempotency key from a question id or policy version:

```python
from reactifact.recipes import EffectLedger

with EffectLedger("effects.db") as ledger:
    intent, created = ledger.reserve_intent(
        "ORD-1042", kind="refund", payload={"currency": "USD"}
    )
    # intent.idempotency_key == "refund:ORD-1042"; write before the call
    attempt = ledger.start_attempt("ORD-1042")
    ledger.finish_attempt(attempt.attempt_id, status="succeeded")
    ledger.settle_intent("ORD-1042", status="succeeded")
```

- One immutable intent per `(order_id, kind)`; attempts are a separate log and
  never define identity. Duplicate reservations return the existing row.
- Look rows up by `order_id`, not by key string; lock the business key before
  reading/settling and keep the lock timeout short/retryable.
- `reconcile_pending(resolver)` settles pending rows deterministically by id;
  `prune(max_age_days=..., dry_run=True, protected_keys=...)` uses DB time,
  refuses pending/open rows and protected keys, caps each run and returns a
  digest of the would-delete set. Retention is separate from trace retention.
- Compensation is an explicit new record/state, never a retroactive undo.
  `POSTGRES_LEDGER_DDL` documents the PostgreSQL shape; the SQLite class is the
  reference implementation. For PostgreSQL use `PostgresEffectLedger(dsn,
  schema="reactifact")` (psycopg, `pg` extra) with the same API,
  advisory-key locks and `apply_postgres_ledger_migrations` /
  `POSTGRES_LEDGER_MIGRATIONS` migration helpers (pre-release tables are
  adopted idempotently and versions recorded in `effect_ledger_migrations`).
- Compose with the core outbox via `LedgerOutboxDispatcher(ledger, execute)`
  (`dispatcher=dispatcher` or `.dispatch`): defaults `order_id` to
  `payload["order_id"]` and ledger kind to `action.data.kind` (override with
  `order_id_of=`/`kind_of=`). Success settles the intent with an optional
  receipt; `DispatchOutcome.failed(...)` records a failed attempt; an exception
  or `DispatchOutcome.unknown(...)` records an unknown attempt with any
  receipt — both leave the intent pending for retry/reconcile. Redelivery of an
  already succeeded/compensated intent skips the call, while a terminal failed
  intent returns a failed outcome without re-sending. Core outbox works without
  it and classifies outcomes with `DispatchOutcome`; unclassified exceptions
  become `unknown` until the app calls `context.resolve_action(...)`.

## When not to use it

- An artifact with a single natural id can use that id directly.
- A value that is not entity-like (an event payload, a one-off report) may not
  need a key.
- Do not invent a key whose `field` is missing from the actual model; the guard
  becomes silently unreachable. Validate the contract and test the second
  write.

The point is not “every artifact needs a key”; it is that one stable id scheme
must be shared by the guard, the producer, the reader and the cleanup.
