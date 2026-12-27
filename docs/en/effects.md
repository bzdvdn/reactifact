# Node contract and changes (§24)

> A Flow node describes what should change by **returning a typed result**; the
> runtime compiles it into one atomic patch. `Effects` is the low-level escape
> hatch when a node body needs batched/conditional writes or a handle before
> commit. Almost no app code builds a `Patch` by hand.

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked, SUPPORTED_BY


class Document(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(
    doc: Artifact[Document],
    evidence: Evidence,
) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=doc.data.text), id=f"answer:{doc.id}"),
        links=((SUPPORTED_BY, evidence),),
    )


flow = Flow("qa")
doc = flow.input(Document)
evidence = flow.node(extract_evidence, inputs={"doc": doc}, name="evidence")
out = flow.node(
    answer,
    inputs={"doc": doc.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(out)
```

## Returning changes

| Return | Effect |
| --- | --- |
| `Answer(...)` | create artifact; node `provenance=` links inputs |
| `Artifact(Answer(...), id=...)` | explicit stable id; same id refreshes it |
| `Linked(value, links=((relation, target),))` | create + explicit provenance |
| `Updated(data, id=..., expected_version=...)` | optimistic update of an existing artifact |
| `Deleted(target, reason=...)` | delete + `Deletion` marker |
| `Human[Approval](...)` | create a HITL `PendingQuestion`; answer bridges to `Approval` |
| `Outbox(payload, idempotency_key=...)` | enqueue a `PendingAction` for the dispatcher |
| `tuple[...]` / `list[...]` | multiple outputs from one run |
| `None` | no change this run |

`flow.node(..., provenance=...)` defaults to `DERIVED_FROM` from the
triggering/gating inputs. Pass `provenance=None` when the node returns `Linked`
with explicit edges, or pass a relation name/`True`.

## Idempotency

For re-derivable work, use a stable id and check the context before returning:

```python
# not-run: illustrative
async def answer(context, question: Artifact[Question]) -> Artifact[Answer] | None:
    artifact_id = f"answer:{question.id}"
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Answer(text=question.data.text), id=artifact_id)
```

`ArtifactKey` packages the id scheme for reuse across writes, guards and cleanup
(`ArtifactKey(Answer, prefix="answer", field="query_id")`). `Updated(...,
expected_version=...)` opts into optimistic concurrency (`ArtifactConflict`
instead of silent overwrite).

## Low-level `Effects`

Inside a node body that needs imperative writes (batch/conditional, or a link
handle before commit), take `context: Context` and use the runtime's effect slot
via `current_effects()` (or an injected `Effects` in low-level integrations):

```python
# not-run: illustrative
from reactifact.effects import current_effects

effects = current_effects()
handle = effects.create(Answer(text="..."), id="answer:q1")
if handle is not None:
    handle.link("supported_by", evidence_id)
effects.update(existing_artifact, status="answered")
effects.delete(scratch_artifact)
```

Methods: `create`, `create_once`, `create_once_from`, `upsert`, `update`,
`delete`, `link`, `unlink`. `create` returns a `Handle` valid as a link target
before commit. `Effects` writes into the same atomic patch as return values;
parallel nodes never see each other's writes and a failed attempt is discarded
whole.

## HITL

Return `Human[AnswerModel](question, kind="approve", id=...)`. The runtime
creates a `PendingQuestion` with `resolution_schema` from `AnswerModel`; after
`ctx.resume(question_id, answer)` an `AnswerModel` artifact is written and
downstream ports continue. `context.pending_questions()` lists waiting asks.
Use `validate_answer(question.resolution_schema, answer)` (or
`Chat.respond(...)` / `POST /api/chat/answer`) to validate a form/API payload
before resuming.

## Outbound side effects

Never send email/call webhooks inside a node. Return
`Outbox(payload, kind=..., idempotency_key=...)`. The runtime commits a
`PendingAction` under `action:{idempotency_key}` and a configured dispatcher
performs it once after commit; replay reads recorded actions without re-sending
and merges dedupe by key.

## Patch vs Effects

| Layer | What it is | Who writes it |
| --- | --- | --- |
| **Node** | typed callable: reads ports → returns change | application (you) |
| **Effects** | imperative change-set slot for a node run | you, only as escape hatch |
| **Patch** | compiled `Create`/`Update`/`Delete`/`Link` operations applied atomically | runtime |

Compiled operations include `Create`, `Update`, `Delete`, `Link`, `Unlink`.
Nothing is applied until the node returns — atomicity is structural.

## Provenance is a query

Explicit links come from `Linked(...)` or `effects.link(...)`; automatic links
come from `flow.node(..., provenance=DERIVED_FROM)` (default). Read them back
with `context.related(artifact_id, relation)`, `context.sources(artifact)` and
`context.why(artifact)`.

```python
from reactifact import CALCULATED_FROM
```

Use `SUPPORTED_BY` for answers/claims, `CALCULATED_FROM`/`DERIVED_FROM` for
derived data. Import relation constants from `reactifact` instead of spelling
strings in application code.

Custom relations are registered explicitly and get a typed handle:

```python
from reactifact import register_relation

REFUND_OF = register_relation(
    "refund_of",
    description="refund decision derived from an order",
    include_in_audit=True,
)
```

`register_relation` returns a `RelationSpec` (serialized as its name string;
`RelationRef = RelationName | RelationSpec | str`). `Linked.links`,
`flow.node(provenance=...)`, `Context.link`, `Effects.link`, `Patch.link` and
recipe `relation=` accept it, while persisted state/sessions still store
strings. Invalid names are rejected; custom names should stay lower snake_case.
Unregistered string relations produce a `unregistered_relation` warning in
`flow.validate()` (an error under `compile(strict=True)`) and an
`unregistered_relation` trace decision for dynamic `Linked` links, while old
persisted contexts remain readable. `build_report()` follows core
`DEFAULT_RELATIONS` plus registered specs with `include_in_audit=True` by
default; pass `relations=[...]` to override and `include_in_audit=False` for
non-provenance links you do not want in receipts.
