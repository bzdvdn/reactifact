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

## When not to use it

- An artifact with a single natural id can use that id directly.
- A value that is not entity-like (an event payload, a one-off report) may not
  need a key.
- Do not invent a key whose `field` is missing from the actual model; the guard
  becomes silently unreachable. Validate the contract and test the second
  write.

The point is not “every artifact needs a key”; it is that one stable id scheme
must be shared by the guard, the producer, the reader and the cleanup.
