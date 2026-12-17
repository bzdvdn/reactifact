# State, ids and provenance

Reference material for the `reactifact` skill. Need it when a step needs to
read more than its trigger, when ids/provenance matter, or when wiring
multi-turn state. A step changes state by returning it; `Effects` is the
low-level escape hatch described in `reactifact-agents/references/effects.md`.

## Reading state

The `Context` is the queryable artifact graph. All methods are safe to call
inside a step:

| Call | Returns |
| --- | --- |
| `context.latest(T)` | the most recent artifact of type `T`, or `None` |
| `context.list_artifacts(T)` | every artifact of type `T` |
| `context.get(id)` | one artifact by id |
| `context.related(id, "supported_by")` | artifacts on the other end of a relation |
| `context.relations(source_id=..., relation=...)` | edges of the graph |
| `context.view()` / `context.snapshot()` | a read-only view / a stable snapshot |

```python
# not-run: illustrative
from reactifact import Artifact, Context
from reactifact._step import Emit, step


@step
async def build_answer(
    context: Context,
    question: Artifact[Question],
) -> Emit[Answer] | None:
    evidence = context.list_artifacts(Evidence)
    best = max(evidence, key=lambda a: a.data.score, default=None)
    if best is None:
        return None
    return Emit(
        Answer(text=synthesize(question.data.text, best.data)),
        links=(("supported_by", best),),
    )
```

## Ids and idempotency

Every artifact has a version and a content hash; re-running a turn does not
duplicate work when ids are stable. Prefer a deterministic id derived from the
inputs (`f"scouted:{query_id}"`) over a random one, and return `Ensure` when a
step may legitimately re-wake:

```python
# not-run: illustrative
return Ensure(SearchDone(query_id=qid), id=f"search:{qid}")
```

When the step is a low-level integration that already holds `effects`, the same
idempotent write is `effects.create_once(SearchDone(...), id=...)`; ordinary
steps should return `Ensure`.

## Provenance is the point

A relation is a first-class artifact edge, not a string in the prose. Link the
answer to what justifies it, and link derived claims to their source:

```python
# not-run: illustrative
return Emit(
    Answer(text=...),
    links=(
        ("supported_by", evidence),
        ("supported_by", claim),
    ),
)
```

`Relate(source, "derived_from", target)` adds a single edge when that is all the
step returns. `effects.create`/`link` remains available to low-level
integrations that need the handle before commit.

Downstream code (and `reactifact.eval`) can then check grounding with
`context.related(answer.id, "supported_by")` instead of trusting the text.

## Multi-turn and sessions

Conversation is a sequence of turns over one evolving context, not a bag of
messages. Keep the same `Context`/`Session` across turns so later turns see
everything earlier ones produced:

```python
from reactifact import SessionStore
# not-run: illustrative
from reactifact.checkpoints import InMemoryKVBackend

app = PIPELINE.to_application()
store = SessionStore(InMemoryKVBackend())
session = await store.open("s1", resources=resources)
runtime = app.runtime(session.context, session=session)
session.context.create(Question(text="first turn"))
await runtime.arun()
session.context.create(Question(text="second turn"))   # same context/session
await runtime.arun()
```

See `docs/en/chat.md` for `Conversation`, `Transcript`, `ChatMemory` and
compaction.

## Persisted type identity

A saved artifact's type is a string — by default the model's **qualified name**
(`module.Qualname`), written automatically and resolved by import on load. You
do **not** call anything to register a type; a module-level `BaseModel`
round-trips as-is. Reach for `reactifact.register_type`/a `TYPE_ID` classvar only
to pin a stable id when you **rename or move** a model, to keep old ids loading
via `aliases`, or to add a `migrate` hook for a field rename. A model that is not
importable in a new process (`__main__`, a notebook, a class inside a function,
`pydantic.create_model`) is the one case that *needs* an explicit `type_id`.

## Determinism

Given the same seeds and the same LLM responses, a run is reproducible: the
runtime is a fixpoint over a set of enabled triggers. For tests and evals this
means you can record LLM calls once (`ReplayLLM`) and assert on the *artifacts*
afterwards — see the `reactifact-testing` and `reactifact-eval` skills.

## Outbound side effects

State changes replay; the *world* does not. Never send an email or call a
webhook inside a step — return `Act(kind, key=..., payload=...)` from
`reactifact.interaction`, then let `Runtime(dispatcher=...)` perform it once
after the commit. The stable id
(`action:{key}`) makes retries and merged branches converge on one action, and
state replay never re-sends it.
