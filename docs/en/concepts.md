# Concepts

The full design rationale lives in
[constitution.md](../constitution.md). This page is the operative overview:
the six building blocks and how they interact.

## 1. Context

`Context` is the versioned working state. Like git, it keeps a history of
commits, each commit being the result of applying one or more **patches**.

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import FileSystemSource

ctx = Context(
    resources=RuntimeResources(
        sources={"docs": FileSystemSource("./docs")},
    )
)
```

Key capabilities:

| Capability | Purpose |
| --- | --- |
| `create / update / delete` | encode intent (delegated per-run to agents) |
| `list_artifacts(Model)` | query the current state by artifact type |
| `view((M1, M2), condition=…)` | query a type join for decisions/chat memory |
| `related(artifact_id, relation)` | walk the provenance graph |
| `announce(message, kind=…)` | emit a progress/status event to the UI |
| `diff / checkout / merge` | inspect or unwind history; merge forks |

`Context.resources` carries what is *not* state: providers (the LLM, an
embedder), sources, and arbitrary app resources (a price catalog, an image
directory). Agents read them; they never persist them.

## 2. Artifact

An `Artifact` is an immutable handle `(id, version, data, content_hash, …)`
where `data` is a `pydantic` model. Artifacts are **first-class objects**, not
string blobs. Every revision lives in the context's `ArtifactStore`; reads via
`Context.artifact_version`/`version_history`/`find_versions`, while
`Artifact.at/history` are compatibility bridges. Mutation is `Context.update`
(or effects), never mutating `artifact.data` in place — the content hash is the
identity.

```python
class Evidence(BaseModel):
    query_id: str
    source: str
    text: str
    score: float
```

Rules of thumb:

- Every artifact has a stable `id`. Prefer stable ids over random ones
  (`answer:{query_id}`, `ref:{stable_id}:{owner}`) — idempotency and
  provenance linking become trivial.
- `query_id` is the conventional owner key when many artifacts belong to one
  workflow turn (a question, a research turn). Recipes and examples rely on it.
- Artifacts are immutable as *data*; change is expressed through patches that
  create new versions.

## 3. Effects & Patch

The authoring surface is the **effects** slot (see
[The step contract](effects.md), §24): a step writes
`create/update/delete/link/upsert` and returns `None`. A class-style step declares
`effects: Effects` in `run()`; a `@step` function uses
`inv.effects`. The runtime compiles the effect set into one atomic
**`Patch`** — its compiled transport.

```python
from reactifact import Effects

async def run(self, effects: Effects) -> None:
    answer = effects.create(Answer(query_id=qid, text=text), id="answer:q1")
    answer.link("supported_by", evidence_id)
    effects.update(some_artifact, status="answered")
    return None
```

The **compiled operations** (`reactifact.operations`):

| Op | Meaning |
| --- | --- |
| `Create` | add an artifact (optionally with a stable `id`) |
| `Update` / `update_fields` | a new revision of an artifact |
| `Delete` | remove an artifact |
| `Link` | connect `source →rel→ target` (provenance) |
| `Unlink` | remove a relation |

`Patch` (the container) is built by the runtime and by the `Agent.run` escape
hatch; effects compose *within* one produce, so nothing is applied until the
runtime compiles — atomicity is structural (§41).

HITL is an `human.ask(...)` → `PendingQuestion`, answered via
`human.resume(...)` (see [patterns](patterns.md)).

## 4. Agent (optional container)

Steps are the model. The engine wraps each step in an implicit agent of one,
so the common case needs no container at all. A
**`Agent`** is the optional container for steps that must share something
operational: one trigger, retry policy, timeout, priority, concurrency limit, or
one atomic commit. `Application(pipeline)` validates the contract and freezes the
definition; `Runtime`
remains the low-level per-turn engine used by adapters.

```python
from reactifact import Agent, Consume, Pipeline

pipeline = Pipeline(seed_type=UserMsg, name="repair")
pipeline.bind(
    Agent("repair_flow", steps=[collect, pick, plan, estimate, approval, assistant]),
    consumes=[Consume(UserMsg), Consume(Project)],
)
RepairFlow = pipeline
```

- `steps` — the unit-of-work instances. A step's `reads` feeds its
  typed inputs and gates it until those artifacts exist; `produces` is the allowed
  create set. Put the primary output first and extra create-only types in the
  same tuple: `produces = (Primary, Extra)`; the old `also_creates=` spelling
  was removed in 0.23, so extra types belong in `produces` itself.
- A binding's `consumes` is the wake contract; a step's `reads` never wakes
  anything on its own. A raw `Agent` without a binding wakes on the union of
  its steps' reads. Typed artifact params missing from an explicit `reads=`
  are added as read-only inputs automatically. `Consume(..., wakes=False)` keeps an explicit
  input without waking; `IdempotentConsume(T, id_of=...)` wakes only while the
  derived target id is absent. `debounce=True` collapses several same-generation
  events into one run; `Consume.by_base(Base)` also wakes on subclasses.
  `JoinConsume`/`AbsentConsume` correlate across types — see
  [patterns](patterns.md).
- An `Agent` subclass overriding `run(event, context)` directly is the
  imperative escape hatch; declarative code keeps contracts on steps and
  bindings.
- The runtime wakes agents on events, respecting budget and concurrency.

`Agent.run(event, context) -> Patch | None` remains the low-level escape
hatch for hand-assembling a `Patch`; it is not a third everyday style.
The 0.x `Agent`/`create_agent` aliases are removed in 0.24; use `Agent(...)`.

## 5. Step

`Step` is where the work happens. A class step declares `reads`/`produces`
and receives typed inputs plus `effects: Effects` in `run()`:

```python
from reactifact import Artifact, Effects, Progress, Step

class EstimateStage(Step):
    reads = (Project,)
    produces = (Project,)

    async def run(
        self,
        project_art: Artifact[Project],
        effects: Effects,
        progress: Progress,
    ) -> None:
        ...
        progress("Считаю смету…")
        effects.update(project_art, stage="estimate")
```

`progress` is optional: it publishes an ephemeral UI status (`ProgressEvent`)
without injecting the whole `Context`. Use it when a step only announces and
then works with an LLM, tools or domain logic. The same resolver also injects
other non-model parameters from `RuntimeResources`. A plain service annotation
is **required** and raises `MissingResourceError` when the app did not register
it: `llm: LLMProvider` is safe when the provider is guaranteed. Use
`llm: LLMProvider | None` only when the step has an offline/fallback path; it
returns `None` instead of failing. An explicitly registered type wins over
artifact resolution, so a pydantic
settings object (`resources.register(Settings, Settings(...))`) can be injected
as a resource; unregistered pydantic models stay artifacts. Keyed values
(two instances of one type, a `list`, a `Callable`, a scalar) use
`Annotated[T, FromKey(KEY)]`; see
[patterns](patterns.md#keyed-resources-and-typed-di).

A step's typed signature is its **read set**; an explicit `reads=` narrows it.
A typed artifact parameter that is not in `reads` is added automatically as a
read-only input:

```python
class PickStage(Step):
    reads = (UserMsg,)          # only a new message satisfies it

    async def run(
        self,
        user: Artifact[UserMsg],
        project: Artifact[Project],  # read-only: collected, never wakes
    ) -> Any:
        ...
```

`project` is still collected, validated and recorded as an input — it just never
wakes the step on its own. If `reads` is omitted, the typed signature derives
its reads. To make one typed input read-only, list the waking types in `reads=`;
every other typed artifact parameter becomes read-only.
`Consume(T, wakes=False)` is the explicit equivalent. `Latest[T]` remains an
ad-hoc context query, not a declared input.

A condition narrows which artifacts match an input:
`Read.by_field`/`Read.by_status` for one equality, or a `Condition` tree inside
`Read.where(...)`/`Read(..., condition=...)` for compound checks. Use
`Consume.by_field`/`by_status` when the condition should also gate the wake.
The runtime filters before calling `run()`, and `read.describe()` exposes the
condition to contracts and UIs. See [patterns](patterns.md#filtering-inputs-with-conditions).

`T` injects the data model, while `Artifact[T]` injects the handle (id, version,
for `Edit`/links). Add `| None` to either form when the input may be absent:
`Artifact[T] | None` gives the handle or `None`, not the data model.

The function form takes the same typed parameters:

```python
@step(produces=Answer, reads=Evidence)
def answer(evidence: Evidence) -> Answer:
    return Answer(text=evidence.text)
```

A step that needs the trigger id, the raw event, the per-turn request or the
effect slot takes one `inv: StepInvocation` instead — the low-level form.

Returning a model is create-sugar; `effects.*` is for updates, links, HITL and
extra creates. `produces` validates every create type, including effect-created
ones. See [effects](effects.md) and [patterns](patterns.md).

Convention: **determinism first** (§67). Eligibility is decided by the step's
`reads`/`When` selectors, not by a manual graph edge; LLM use is reserved for
genuinely generative tasks and is wrapped with a schema + fallback.

## 5.0 Wiring above agents: `Pipeline`

`Agent`/`Step` hold work and typed needs. A `Pipeline` declares who reacts to
which artifact; `Application(pipeline)` builds a runnable app while `app.pipeline` stays
the same definition:

```python
from reactifact import Application
pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
pipeline.bind(classify, consumes=Question)
pipeline.bind(answer, consumes=Route)
pipeline.mount(tool_agent, consumes=Question)  # a PipelineFragment: tool + finish phases
app = Application(pipeline)
app.pipeline  # the Pipeline definition
result = app.run(Question(text="..."))
```

A binding is a `Consume` on an artifact event — never a direct call to another
agent. `Pipeline.mount` adds every binding a fragment returns; a tool loop is two
bindings (`name:tool` + `name:finish`).

For ordered barriers use stages; the same `Pipeline` then carries `.stages` and a staged turn schedule:

```python
with pipeline.stage("collect", wake="turn"):
    pipeline.bind(collect, consumes=Question)
with pipeline.stage("answer", wake="context"):
    pipeline.bind(answer, consumes=Evidence)
```

Bindings cannot be mixed: either all are inside stages or all are flat. `pipeline.branch(on=TurnIntent, key=..., cases={...})` compiles to
`Consume(on, condition=...)`; `Agent`s stay pure and reusable.

## 5.1 Run conditions (guards)

A `Guard` decides whether a step runs; it is not input validation. `pre` sees
`context`, `event` and `trigger` **before** typed inputs resolve, so it can skip
a step that would otherwise raise `MissingInputError` (`Guard.idempotent`,
`Guard.field`, `Guard.event`). `post` sees the resolved `StepInvocation`, so it
can inspect `inputs` (`Guard.ready`, `Guard.has`). A denial records a
`skipped_guard` decision and runs no step.

```python
@step(reads=Question, produces=Answer, guard=Guard.idempotent(AnswerKey))
def answer(question: Question) -> Ensure:
    return Ensure(Answer(...), id=AnswerKey(question.query_id))
```

`ArtifactKey` names a stable id so the guard, the write and `Read.idempotent`
all target the same artifact instead of rebuilding `f"answer:{id}"` in three
places.

## 5.2 Ordered stages

A `Pipeline` is reactive by default: every binding runs whenever its consumes
match. `pipeline.stage(...)` adds **quiescence barriers**: bindings inside a
stage stay reactive, and the next stage starts only when the current one
settles. A later event can re-enter an earlier stage with `reopen=True`,
bounded by the turn budget.

```python
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
with pipeline.stage("collect"):
    pipeline.mount(collector)
with pipeline.stage("answer"):
    pipeline.mount(answerer)
```

The per-turn strategy follows the definition: `StagedSchedule` when the
pipeline declares stages, `ReactiveSchedule` otherwise. Bindings not named by any stage run in a final `extras` stage (coverage is by agent name); this is
where Chat-owned memory agents land. A stage wakes on artifacts produced earlier
in the same turn by default; `Stage(wake="context")` also seeds from long-lived context
artifacts, and `Stage(wake="events")` relies on pending events only. After a
completed staged turn, pending events that no binding can consume are dropped
before the final save; `RunConfig(drain_unmatched_events=False)` keeps them for
debugging, and `RunConfig(post_turn=...)` runs a sync/async cleanup hook after
the schedule and before the save.

## 6. Provenance

Every derived artifact links to what produced it. The runtime records
**reads and writes** automatically; your code adds domain relations via
`patch.link`:

```text
Answer ──supported_by──► Claim ──derived_from──► Evidence ──extracted_from──► Doc
```

Why this matters:

- **Explainability** — "show your sources" is a query over relations, not LLM
  memory.
- **Scoring** — an answer's strength is the conjunction of its claims'
  confidence and their evidence support.
- **Deterministic auditing** — every run trace includes the reads/writes of each
  agent span.

## Supporting pieces

- **`Budget` / `RunOutcome` / `RunStats`** — limit runs, iterations, wall-clock,
  tool calls, and LLM tokens/cost; on exhaustion the runtime stops and reports
  the outcome (`RunStats` carries the token/cost totals; cost needs an injected
  `pricer`).
- **`Event` / `EventType`** — the wire format of "something changed"; agents are
  woken by artifacts' create/update events, and the announce mechanism emits
  `status` events on the way to the UI. `ARTIFACT_STALE` fires automatically
  when an artifact's recorded dependency (§43-44) gets a newer version — opt
  in with `Consume.on_stale(Type)` (or the explicit `Consume(Type, event_types=[...])`).
- **`Trigger`** — secondary enter conditions for a produce (e.g. a periodic or
  timer-based wake), independent of the artifact reads. `context_condition`
  is the two-artifact form (needed for joins/correlation); `debounce` is the
  hint `Runtime` reads to collapse repeat events into one run.
- **`Session` / `SessionStore`** — durable, per-chat working memory across
  requests, backed by a KV checkpoint (file or SQLite); `Context.compact(...)`
  bounds a long session's history.

## Which API do I use?

This is a ladder, not more concepts: start at the first row and only descend
when the task actually needs it.

### Authoring a step

| Need | Use | Notes |
| --- | --- | --- |
| One typed transformation | `@step(produces=..., reads=...)` | return the produced model, or use `inv.effects` for updates/links |
| Typed inputs, several effects, HITL | class `Step` with `run(..., effects: Effects)` | the full form; see [Effects](effects.md) |
| Hand-assembled operations / imperative agent | `Patch`, `Agent.run(event, context)` | escape hatch, not the everyday style |

### Scheduling

| Need | Use |
| --- | --- |
| React to a type | `Consume(Type)` |
| Only one lifecycle event | `Consume.on_create(Type)`, `Consume.on_update(Type)`, `Consume.on_delete(Type)`, `Consume.on_stale(Type)` |
| Conditional edge | `Consume.by_status(...)` / `Consume.by_field(...)`, `Annotated[T, When(...)]` |
| Read without waking / latest / scoped lookup | a typed param missing from explicit `reads` (automatic), `Consume(..., wakes=False)`, `Latest[T]`, `Scope(...)`, `scope=` on `Step`/`@step` |
| Cross-turn history | `Annotated[list[Artifact[T]], Unscoped()]` / `Annotated[Latest[T], Unscoped()]` (omit it from explicit `reads=`) |
| Periodic/join/absent/debounced | `Trigger`, `JoinConsume`, `AbsentConsume`, `debounce=True` |

### Streams

| Need | Use |
| --- | --- |
| Canonical chat UI | `ChatEvent` from `Chat.stream()` / `create_chat_router` |
| Live UI / Studio / token deltas | `RunEvent` from `Runtime.astream_events(stream_mode=...)` |
| Simple CLI/status | `ProgressEvent` from `Runtime.astream()` (legacy status stream) |

### Persistence and memory

| Need | Use |
| --- | --- |
| Continue a conversation | `SessionStore` + `session_id` |
| Bound/summarize the prompt | `ChatMemory` (`WindowPruner` / `RollingDigestSummarizer`) |
| Remember facts across sessions | `MemoryStore` (`recipes`) |
| Inspect/rewind a turn | `ContextCheckpoint` (`context.checkpoints()` / `at()`) |
| Try alternative paths | `context.branch()` + `merge()` |

### Resource ownership

`RuntimeResources.aclose()` closes `llm` and `embedder`, plus every typed
resource registered with `owned=True` — in reverse registration order, before
the providers. Owned clients are duck-typed: an async `aclose()` or a sync
`close()`.

```python
resources.register(
    ImageRenderSettings,
    ImageRenderSettings(provider=image_from_env(), out_dir=...),
    owned=True,
)
...
await resources.aclose()  # owned resources, then embedder, then llm
```

Everything else (`sources`, shared clients, `MemoryStore`, DB pools) is
app-owned: leave `owned=False` (the default) and close it in your lifespan, not
per turn. An app-wide instance has one owner: `Application`; `app.run()`,
`app.chat()` and `app.daemon()` share it, and `await app.aclose()` (or
`async with app:`) closes it when the app created it. A callable
`RunConfig.resources` factory owns each returned instance and closes it after
that scope — `Chat` does this per turn.
