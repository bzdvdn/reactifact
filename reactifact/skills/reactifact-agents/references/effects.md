# Returning changes and the Effects escape hatch

A step changes state by **returning** a model or a return-style instruction. The
runtime compiles that return value into one atomic patch, exactly as it compiles
the low-level effect slot. `Effects` is the escape hatch for imperative,
batched or conditional writes — not the default authoring style.

## Return-style first

| Return | Meaning |
| --- | --- |
| `Answer` | create the primary output; `@step` infers `produces` |
| `Answer | None` | create only when there is something honest to emit |
| `tuple[Answer, Extra]` / `list[Answer]` | create several artifacts |
| `Ensure(model, id=...)` / `Ensure(model, source=trigger)` | create once by id or from a source |
| `Emit(model, id=..., links=(...))` | create or refresh by id, with provenance |
| `Edit(artifact, field=...)` | patch fields of an existing artifact |
| `Drop(artifact)` | delete one artifact |
| `Relate(source, "supported_by", target)` | add a provenance edge |
| `Act(kind, key=..., payload=...)` | record an outbound intent for the dispatcher |
| `Ask(...)` / `Resume(...)` | pause for a human (HITL) |

```python
# not-run: illustrative
@step
def answer(question: Artifact[Question]) -> Ensure[Answer]:
    return Ensure(
        Answer(text=question.data.text.upper()),
        source=question,
        prefix="answer",
    )
```

`Ensure` is a no-op when the artifact already exists; `Emit` refreshes it.
`@step` infers `produces` from the return annotation, so pass `produces=` only
for `None`, `Patch`, bare `Emit`/`Ensure`, or an effects-only step. A step that
creates nothing declares `produces=()`; `deletes=` documents its delete
contract (the runtime does not gate on it).

Provenance can be attached in the same return:

```python
# not-run: illustrative
return Emit(
    Answer(text="42"),
    id=f"answer:{question.id}",
    links=(("supported_by", evidence),),
)
```

## When `Effects` is the right tool

Take `effects: Effects` only when the step cannot express the change as a
return value:

- it needs a `Handle` to link **before** the artifact is committed;
- the writes are assembled in a loop or depend on several conditional checks;
- a custom transport/scheduler builds a `Patch` itself;
- an integration genuinely has to read raw context and write back.

```python
# not-run: illustrative
handle = effects.create(Answer(text="..."))               # random id
handle = effects.create(Answer(text="..."), id="ans:q1")  # stable id
effects.create_once(SearchDone(qid=q), id=f"search:{q}")  # Ensure equivalent
effects.upsert(Summary(qid=q, text="..."), id=f"summary:{q}")
effects.update(report, status="approved")
effects.link(answer, "supported_by", evidence)
effects.unlink(answer, "supported_by", evidence)
effects.delete(scratch)
```

`create` returns a `Handle` that is a valid link target before commit.
`create_once`/`upsert` make a re-waking step idempotent; `update`/`link`/
`unlink`/`delete` are the imperative counterparts of `Edit`/`Relate`/`Drop`.
`link`/`unlink` also accept a `Handle` or an id string.

Do not build `Patch` objects by hand unless you are writing a recipe or a
transport. `Effects` writes into the same atomic slot as a return value:
parallel steps never see each other's writes, and a failed attempt is discarded
as a whole.

## Asking a human (HITL)

Return `Ask` from the step; the runtime pauses the flow and emits a
`PendingQuestion`:

```python
# not-run: illustrative
from reactifact.interaction import Ask

@step
def ask(trigger: Artifact[Any]) -> Ask:
    return Ask("Approve this report?", kind="approve")
```

A step that consumes the resolved question returns `Resume(question, answer)`.
`Ask.apply()` exists for the rare case where the step needs the resulting
`Handle[PendingQuestion]` before commit.

## Outbound side effects (outbox)

Never send an email or call a webhook inside a step. Return `Act` and let a
`Runtime(dispatcher=...)` perform it once after the commit:

```python
# not-run: illustrative
from reactifact.interaction import Act

@step
def notify(trigger: Artifact[Any]) -> Act:
    return Act(
        "notify",
        key=f"notify:{order_id}:email",
        payload={"to": email},
    )
```

`Act` writes a `PendingAction` under the stable id `action:{key}`, so retries
and merges never create a second one. Replay reads the recorded action without
re-sending it; see `reactifact-observability`.

## Reading current effects

`current_effects()` returns the active `Effects` (or `None`) outside the
parameter form. `is_empty()` tells you whether a change is pending;
`to_patch()` compiles the slot into the `Patch` the runtime merges. Normal steps
do not need either.

## Why not mutate?

Assigning to `context.state[...]` or to `artifact.data` changes state outside
the patch machinery: no atomicity, no events, no trace, no optimistic
concurrency. A return value and an `Effects` write both become one commit; a
direct mutation becomes none.
