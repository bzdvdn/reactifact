# Effects and state

State lives in typed artifacts in a `Context`; nodes return changes and the
runtime commits them atomically. Never mutate `artifact.data` or a shared dict.

## Reading state

Inside a node body, typed parameters are the normal read path:

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Artifact, Flow


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question, evidence: Artifact[Evidence]) -> Answer:
    return Answer(text=f"{question.text}: {evidence.data.text}")
```

Use `context: Context` only when the node body needs a query that is not a
typed input (for example a cross-turn history scan, `context.get(id)` for
idempotency, or `context.announce(...)` for UI progress).

## Returning changes

- Return a Pydantic model to create an artifact.
- Return `Artifact(model, id=...)` when the id must be stable; returning the
  same id refreshes the artifact.
- Return `Linked(result, links=((relation, target),))` for explicit provenance.
- Return `Updated(model, id=..., expected_version=...)` for optimistic updates.
- Return `Deleted(artifact_or_id, reason=...)` to delete and record a
  `Deletion` marker.
- Return `Human[AnswerModel](...)` for a HITL question, `Outbox(...)` for an
  outbound intent, or `None` for a no-op.

`flow.node(..., provenance=...)` controls the automatic `DERIVED_FROM` links
from created artifacts to their gating/triggering inputs; pass `provenance=None`
when the node returns `Linked` with its own links.

## Idempotency and versioning

Artifacts are immutable snapshots with versions; a new write creates a new
version. For retries/resumes, guard against duplicate work with a stable id:

```python
# not-run: illustrative
async def summarize(context, question: Artifact[Question]) -> Artifact[Answer] | None:
    artifact_id = f"answer:{question.id}"
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Answer(text=question.data.text[:200]), id=artifact_id)
```

Use `Updated(..., expected_version=...)` when a writer must detect concurrent
changes; the runtime raises `ArtifactConflict` before committing a conflicting
generation.

## Low-level Effects

`Effects` (via `current_effects()` or an injected `effects` parameter in
low-level integrations) is an escape hatch for batched/conditional writes:
`create`, `create_once`, `update`, `link`, `unlink`, `delete`. It writes into
the same atomic slot as returned values. Prefer returns in ordinary Flow nodes.

## Determinism and replay

Once committed, artifacts/relations form a deterministic graph. Replays read
committed state without re-running outbound side effects; LLM/tool record-replay
is handled by `ReplayLLM`/`ScenarioLab`. Keep timestamps out of content hashes
and avoid nondeterministic ids when reproducibility matters.
