# Stable ids with `ArtifactKey`

`ArtifactKey` is a named id scheme for one artifact type. It replaces ad-hoc
`f"answer:{qid}"` strings that drift between a guard, a write and a cleanup.

```python
AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")
# AnswerKey("q-42") == "answer:q-42"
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

## Bound key: write with the same id

```python
# not-run: illustrative — Question/Answer are your models
from reactifact import ArtifactKey
from reactifact._step import Ensure, step

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")


@step
def answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(query_id=question.id, text=...),
                  id=AnswerKey(question.id))
```

Use the bound string anywhere an id is accepted: `Ensure`, `Emit`,
`SeedRequest(id=...)` and `KeyedCleanup`. Reach for `Context.create` or
`effects.create_once` only in low-level integrations; a normal step returns
`Ensure`.

## Unbound key: guard and read

Pass the key itself when the API should derive the target from the trigger:

```python
# not-run: illustrative — Topic/Draft are your models
from typing import Annotated
from reactifact._step import Guard, Select, step

AnswerKey = ArtifactKey(Answer, prefix="answer", field="query_id")

DraftKey = ArtifactKey(Topic, prefix="draft", field="id")


@step
def draft(topic: Annotated[Topic, Select.idempotent(DraftKey)]) -> Draft:
    ...


@step(guard=Guard.idempotent(AnswerKey))
def guarded_answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(query_id=question.id, text=...),
                  id=AnswerKey(question.id))
```

`Select.idempotent(DraftKey)` and `Guard.idempotent(AnswerKey)` both call
`key.from_artifact(...)` on the triggering artifact. This is the same scheme as
the write, so a re-wake becomes a no-op instead of a duplicate.

## Cleanup and request seeding

`KeyedCleanup` deletes scratch artifacts by their keys when the terminal
artifact is produced:

```python
# not-run: illustrative
from reactifact import ArtifactKey
from reactifact.recipes.cleanup import add_keyed_cleanup

IntentKey = ArtifactKey(Intent, prefix="intent", field="query_id")
ContextKey = ArtifactKey(DialogueContext, prefix="context", field="query_id")

cleanup = KeyedCleanup(AnswerKey, scratch_keys=[IntentKey, ContextKey])
```

`SeedRequest` accepts an `ArtifactKey` as `id`, so per-request data gets the same
stable address.

## When not to use it

- An artifact with a single natural id can use that id directly.
- A value that is not entity-like (an event payload, a one-off report) may not
  need a key.
- Do not invent a key whose `field` is missing from the actual model; the guard
  becomes silently unreachable. Validate the contract and test the second
  write.

The point is not “every artifact needs a key”; it is that one stable id scheme
must be shared by the guard, the producer, the reader and the cleanup.
