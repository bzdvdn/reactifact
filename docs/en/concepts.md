# Concepts

This page is the current, operative overview of the six building blocks and how
they interact. The original design rationale lives in the historical
[constitution.md](../constitution.md) (0.25 era), which is useful for intent but
not for current API snippets. Accepted decisions are collected in
[Architecture decisions](../decisions/README.md).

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
directory). Groups read them; they never persist them.

## 2. Artifact

An `Artifact` is an immutable handle `(id, version, data, content_hash, …)`
where `data` is a `pydantic` model. Artifacts are **first-class objects**, not
string blobs. Every revision lives in the context's `ArtifactStore`; reads via
`Context.artifact_version`/`version_history`/`find_versions`. Mutation is
`Context.update` (or effects), never mutating `artifact.data` in place — the
content hash is the identity.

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

The common authoring surface is a return-style instruction: `Ensure`
(idempotent create), `Emit` (upsert), `Edit`, `Drop` or `Relate`. The runtime
compiles the instruction into one atomic **`Patch`** — its compiled transport.

```python
from reactifact._step import Ensure, step

@step
def answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(...), source=question)
```

For a batch of conditional writes, or when you need a handle before commit,
inject `effects: Effects` and use `create/update/delete/link/upsert` directly.
A class-style step declares `effects` in `run()`; a `@step` function can take it
too.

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

`Patch` (the container) is built by the runtime; effects compose *within* one produce, so nothing is applied until the
runtime compiles — atomicity is structural (§41).

HITL is an `Ask(...)` → `PendingQuestion`, answered via `Resume(...)` (see [patterns](patterns.md)).

## 4. Group (the scheduling unit)

Steps are the work. A **`Group`** is one scheduling unit: a named set of
steps that share a wake contract (`on`/`consumes`) and an operational policy —
retry, timeout, fallback, priority, concurrency limit, capabilities. The
engine can wrap a bare step in an implicit agent of one, so the common case
needs no extra container; an explicit `Group` is how several steps share one
commit and one policy. `pipeline.to_application()` validates the contract and
freezes the definition; `Runtime` remains the low-level per-turn engine used by
adapters.

```python
from reactifact._group import Group
from reactifact._pipeline import Pipeline

pipeline = Pipeline(seed_type=UserMsg, name="repair")
pipeline.on(
    [UserMsg, Project],
    Group(steps=[collect, pick, plan, estimate, approval, assistant]),
    name="repair_flow",
)
RepairFlow = pipeline
```

- `steps` — the unit-of-work instances. A step's typed inputs feed it and gate
  it until those artifacts exist; `produces` is the allowed create set. Put the primary output first and extra create-only types in the
  same tuple: `produces = (Primary, Extra)`; the old `also_creates=` spelling
  was removed in 0.23, so extra types belong in `produces` itself.
- An agent's `consumes` is the only *group* wake contract; step annotations
  never wake the group on their own. `pipeline.on(trigger, step)` names the
  group's events. A step without a `StepReaction` keeps the reactive default:
  its required typed inputs also narrow the event and keep it waiting until
  they exist. Use `StepReaction` to make one step's own trigger explicit (then
  its typed parameters are pure reads). `IdempotentConsume(T, id_of=...)`
  wakes only while the derived target id is absent. `debounce=True` collapses
  several same-generation events into one run; `Select[Base].subclasses()` also
  wakes on subclasses. `JoinConsume`/`AbsentConsume` correlate across types —
  see [patterns](patterns.md).
- Steps inside one group may react to different artifacts. A
  `StepReaction(step, on=...)` (or `group.step(step, on=...)`) narrows one
  step without adding anything to the step itself: the group wakes on the
  union, and each step runs only when the event matches its own `on=`.
  A reaction replaces that step's implicit typed-input gate, so its typed
  parameters become pure reads. `StepReaction` is a wake-contract wrapper, not
  a `Step` subclass: the wrapped `Step` stays pure and reusable. See
  [patterns](patterns.md#one-group-several-reactions).
- Custom work belongs in a `Step` subclass; a `Group` only groups steps and
  carries the policy. `Patch` remains the low-level transport the runtime
  compiles from effects.
- The runtime wakes agents on events, respecting budget and concurrency.

## 5. Step

`Step` is where the work happens. A class step declares `produces` and
receives typed inputs plus `effects: Effects` in `run()`:

```python
from reactifact import Artifact, Effects, Progress
from reactifact._step import Step

class EstimateStage(Step):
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
`Annotated[T, KEY]`; see
[patterns](patterns.md#keyed-resources-and-typed-di).

A step's typed signature is its **input set**. `pipeline.on(trigger, step)` declares
what wakes the step; every other typed parameter is a read:

```python
class PickStage(Step):
    async def run(
        self,
        user: Artifact[UserMsg],
        project: Artifact[Project],
    ) -> Any:
        ...
```

Mount it with `pipeline.on(UserMsg, PickStage())`; `user` is the triggering
artifact, while `project` is collected and recorded as an input. The trigger may
be a type, `Select[UserMsg].on_create()` or `Select[UserMsg].by_field(...)`.
`Annotated[T, Select...]` remains only for choosing *which* artifact a parameter
sees.
`Annotated[T, Latest()]` is an ad-hoc context query, not a declared input.
Use an explicit `pipeline.on(trigger, step)`; a step without a reaction still
gates on its required typed inputs. `StepReaction` replaces that gate when the
step needs its own trigger.

`Group.on=` stays explicit: it is the group's wake contract (`group.on` exposes
it; the internal runtime form is `group.consumes`). `pipeline.on(...)` is the
canonical way to create that group; if it names a type the group does not
consume, `pipeline.validate()` reports `step_unreachable`.

Gate precedence, when several declarations exist: `Group.on=` is the outer
wake contract; a `StepReaction` replaces that step's implicit gate; `select=`
is an explicit low-level input/gate contract; `Annotated[T, Select...]` only
chooses *which* artifact a parameter reads and is not a gate.

A condition narrows which artifacts match an input:
`Select.by_field`/`Select.by_status` for one equality, `Select.by_fields({...})`
for a field mapping, `Select.by_id(...)`/`Select.by_key(...)` for one exact id,
or a `Condition` tree inside `Select.where(...)` for
compound checks. Use `Consume.by_field`/`by_status` when
the condition should also gate the agent wake.
The runtime filters before calling `run()`, and `select.describe()` exposes the
condition to contracts and UIs. For per-parameter filters without `Annotated`,
use `@step(selects={name: Select})` / `Step(selects={...})`: unknown names,
collaborators, multi-type unions and bound-type mismatches are rejected when the
step is built. See [patterns](patterns.md#filtering-inputs-with-conditions).

`T` injects the data model, while `Artifact[T]` injects the handle (id, version,
for `Edit`/links). Add `| None` to either form when the input may be absent:
`Artifact[T] | None` gives the handle or `None`, not the data model.

The function form takes the same typed parameters:

```python
@step
def answer(evidence: Evidence) -> Answer:
    return Answer(text=evidence.text)
```

A step that needs the trigger id, the raw event, the per-turn request or the
effect slot takes one `inv: StepInvocation` instead — the low-level form.

Returning a model is create-sugar; `effects.*` is for updates, links, HITL and
extra creates. The return annotation is the default `produces`; pass
`produces=` only when effects create types dynamically (`-> None`) or the
output cannot be inferred (`-> Patch`, bare `Emit`/`Ensure`). `produces`
validates every create type, including effect-created ones. See
[effects](effects.md) and [patterns](patterns.md).

Convention: **determinism first** (§67). Eligibility is decided by the step's
typed inputs and `Select` metadata, not by a manual graph edge; LLM use is reserved for
genuinely generative tasks and is wrapped with a schema + fallback.

## 5.0 Wiring above steps: `Pipeline`

`Step` holds work and typed inputs; `Group` adds the wake contract and
policy. A `Pipeline` declares who reacts to which artifact;
`pipeline.to_application()` builds a runnable app while `app.pipeline` stays the
same definition:

```python
from reactifact import Application
from reactifact._group import Group
pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
pipeline.on(Question, classify, name="classify")
pipeline.on(Route, answer, name="answer")
pipeline.on(Question)  # fragment: tool + finish phases, tool_flow
app = pipeline.to_application()
app.pipeline  # the Pipeline definition
result = app.run(Question(text="..."))
```

An agent is a `Consume` on an artifact event — never a direct call to another
step. `Pipeline.mount` adds every agent a fragment returns; a tool loop is two
agents (`name:tool` + `name:finish`).
`on` and `mount` are complementary:

| You have | Use |
| --- | --- |
| one step and its trigger | `pipeline.on(trigger, step)` |
| a group without `on=` | `pipeline.on(trigger, group)` |
| a prebuilt group with `on=` | `pipeline.mount(group)` |
| a fragment or sequence | `pipeline.mount(...)` |

`group.on` is the canonical wake-contract view; `group.consumes` remains a
compatibility attribute for existing integrations.


For ordered barriers use stages; the same `Pipeline` then carries `.stages` and a staged turn schedule:

```python
with pipeline.stage("collect", wake="turn"):
    pipeline.on(Question, collect, name="collect")
with pipeline.stage("answer", wake="context"):
    pipeline.on(Evidence, answer, name="answer")
```

Groups cannot be mixed: either all are inside stages or all are flat. `pipeline.branch(on=TurnIntent, key=..., cases={...})` compiles to
`Consume(on, condition=...)`; `Group`s stay reusable.

## 5.1 Run conditions (guards)

A `Guard` decides whether a step runs; it is not input validation. `pre` sees
`context`, `event` and `trigger` **before** typed inputs resolve, so it can skip
a step that would otherwise raise `MissingInputError` (`Guard.idempotent`,
`Guard.field`, `Guard.event`). `post` sees the resolved `StepInvocation`, so it
can inspect `inputs` (`Guard.ready`, `Guard.has`). A denial records a
`skipped_guard` decision and runs no step.

```python
@step(guard=Guard.idempotent(AnswerKey))
def answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(...), id=AnswerKey(question.query_id))
```

`ArtifactKey` names a stable id so the guard, the write and `Select.idempotent`
all target the same artifact instead of rebuilding `f"answer:{id}"` in three
places.

## 5.2 Ordered stages

A `Pipeline` is reactive by default: every agent runs whenever its consumes
match. `pipeline.stage(...)` adds **quiescence barriers**: agents inside a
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
pipeline declares stages, `ReactiveSchedule` otherwise. Groups not named by any stage run in a final `extras` stage (coverage is by agent name); this is
where Chat-owned memory agents land. A stage wakes on artifacts produced earlier
in the same turn by default; `Stage(wake="context")` also seeds from long-lived context
artifacts, and `Stage(wake="events")` relies on pending events only. After a
completed staged turn, pending events that no agent can consume are dropped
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
| One typed transformation | `@step` + a return annotation | return the produced model, or use `inv.effects` for updates/links |
| Typed inputs, several effects, HITL | class `Step` with `run(..., effects: Effects)` | the full form; see [Effects](effects.md) |
| Hand-assembled operations | `Patch` / `Effects` inside a custom `Step` | escape hatch, not the everyday style |

### Scheduling

| Need | Use |
| --- | --- |
| React to a type | `Type` |
| Only one lifecycle event | `Select[Type].on_create()`, `Select[Type].on_update()`, `Select[Type].after_delete()`, `Consume.on_stale(Type)` |
| Conditional edge | `Consume.by_status(...)` / `Consume.by_field(...)`, `Annotated[T, Select.by_field(...)]` |
| Step reaction / input without gating / latest / scoped lookup | `pipeline.on(trigger, step)` (or `Select[T]...`), `Annotated[T, Latest()]`, `Scope(...)`, `scope=` on `Step`/`@step` |
| Cross-turn history | `Annotated[list[Artifact[T]], Select.all().unscoped()]` / `Annotated[T, Latest(), Unscoped()]` |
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
