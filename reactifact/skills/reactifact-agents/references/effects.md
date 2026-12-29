# Returning changes, provenance and the Effects escape hatch

A Flow node changes state by **returning** a value. The runtime compiles that
return value into one atomic patch. `Effects` remains available inside a node
body as a low-level escape hatch, but it is not the default authoring style.

## Return-style first

| Return | Meaning |
| --- | --- |
| `Answer(...)` | create artifact; provenance follows the node's `provenance=` |
| `Artifact(Answer(...), id="...")` | create/refresh with an explicit stable id |
| `Answer \| None` | create only when there is an honest result |
| `tuple[A, B]` / `list[Artifact[T]]` | multiple outputs from one run |
| `Linked(..., links=((relation, target),))` | explicit provenance edges |
| `Updated(model, id=..., expected_version=...)` | optimistic update of an existing artifact |
| `Deleted(artifact_or_id, reason=...)` | delete + emit a `Deletion` marker |
| `Human[AnswerModel](...)` | HITL `PendingQuestion` whose answer becomes `AnswerModel` |
| `Outbox(payload, idempotency_key=...)` | enqueue a `PendingAction` for the dispatcher |
| `None` | no change |

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Artifact, Linked, SUPPORTED_BY


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Artifact[Question], evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

`provenance=` on `flow.node` defaults to `DERIVED_FROM`: created artifacts link
to the triggering/gating inputs. Use `provenance=None` when the node provides
its own links, or pass an explicit `RelationName`/`RelationSpec`/`True`.

Custom relations are typed and validated via `reactifact.register_relation`:

```python
# not-run: illustrative
from reactifact import Linked, register_relation

REFUND_OF = register_relation(
    "refund_of",
    description="refund derived from an order",
    include_in_audit=True,
)

# Linked(..., links=((REFUND_OF, order_artifact),))
```

Core `RelationName` constants and registered `RelationSpec`s are accepted by
`Linked.links`, `flow.node(provenance=...)`, `Context.link`, `Effects.link`,
`Patch.link` and recipe `relation=`; storage stays the relation name string.
Unregistered strings warn in `flow.validate()` (`unregistered_relation`) and
record a trace decision for dynamic links; `compile(strict=True)` escalates the
warning. `build_report()` follows core relations plus registered specs with
`include_in_audit=True` by default.

## Stable ids and idempotency

Use explicit ids derived from the domain key when a node can re-run after a
retry or resume:

```python
# not-run: illustrative
async def summarize(context, question: Artifact[Question]) -> Artifact[Answer] | None:
    artifact_id = f"answer:{question.id}"
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Answer(text=question.data.text[:200]), id=artifact_id)
```

`ArtifactKey` packages the id scheme for reuse across writes, guards and
cleanup (see `ids-and-keys.md`). `Updated(..., expected_version=...)` protects
concurrent writers; `Deleted(...)` removes scratch artifacts and records a
`Deletion` marker.

## When `Effects` is still the right tool

Inside a node body you may take `context: Context` (or `effects: Effects` in a
low-level integration) when you need:

- a batch of conditional writes assembled in a loop;
- a handle to link before commit;
- an integration that must read raw context and write back.

```python
# not-run: illustrative
handle = effects.create(Answer(text="..."))                 # random id
handle = effects.create(Answer(text="..."), id="ans:q1")    # stable id
effects.create_once(SearchDone(qid=q), id=f"search:{q}")    # idempotent
effects.upsert(Summary(qid=q, text="..."), id=f"summary:{q}")
effects.update(report, status="approved")
effects.link(answer, SUPPORTED_BY, evidence)
effects.unlink(answer, SUPPORTED_BY, evidence)
effects.delete(scratch)
```

Return values and `Effects` write into the same atomic slot: parallel nodes
never see each other's writes and a failed attempt is discarded whole.

## Asking a human

Return `Human[Approval](question, kind="approve")` from a node. The runtime
creates a `PendingQuestion` with the answer schema derived from `Approval`;
after resume (`ctx.resume(question_id, ...)`) an `Approval` artifact is written
and downstream ports continue. Approval recipes (`add_approval_gate`,
`add_approval_interpreter`, `add_approval_clarifier`) package the common loop.

## Outbound side effects

Never call an email/webhook inside a node. Return
`Outbox(payload, idempotency_key=...)` (or enqueue an `Act` in legacy
integrations); the runtime dispatcher performs it once after commit under the
stable `PendingAction` id. For business-critical effects, wrap the dispatcher
with `reactifact.recipes.LedgerOutboxDispatcher(ledger, dispatch)` to add
durable business-key intents/attempts and reconciliation (optional companion;
core outbox does not require it).

## Why not mutate?

Assigning to `context.state[...]` or to `artifact.data` changes state outside
the patch machinery: no atomicity, no events, no trace, no optimistic
concurrency. Returning a value (or writing to the node's effect slot) becomes
one commit.
