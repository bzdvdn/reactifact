---
name: reactifact-agents
description: Author reactifact agents deeply — Agent/Step/Read/Consume contracts, scope and cross-turn history, lifecycle forms (on_create, on_update, on_stale, after_delete), the advanced Read variants (idempotent, join, correlated, absent), Effects and return-style instructions, ids and idempotency, provenance links, side-effect-only steps, triggers, priority and concurrency. Use when writing or reviewing the Agent/Step/Read/effects layer of a reactifact pipeline, when wiring multiple agents that must run in a particular order or only when a set of artifacts exists, or when an agent runs too often, too rarely, or produces duplicates. Not for model calls or prompts (`reactifact-llm`) or retrieval (`reactifact-rag`).
---

# Authoring agents in reactifact

An agent is a bundle of **steps** (the transformations it runs) and policy.
`Step`s declare their `reads`/`produces`; an `Binding` (or a `Pipeline`) binds
an agent to the artifacts that wake it. `Agent` itself is pure: it has no
`consumes` and no internal wake contract.

```python
# not-run: illustrative — answer/Question are defined below
agent = Binding(
    Agent("answerer", steps=[answer]),
    consumes=[Consume(Question)],
)
```

`@agent` is the one-function shortcut; `Agent(...)` is the constructor for
several steps. Subclassing `Agent` is optional sugar for stateful
class-oriented code, not the default. Overriding `run()` is the imperative
escape hatch, not the ordinary style.

| You need | Use |
| --- | --- |
| one transformation with typed inputs | `@step(reads=..., produces=...)` |
| a one-function agent | `@agent` (wakes on its typed inputs) |
| several steps sharing policy or `self` state | `Agent(steps=[...])` + `Binding(..., consumes=...)` |
| typed app-level wiring and branches | `Pipeline(...).bind(...)` / `.branch(...)` |
| many agents with seed/answer models | `Pipeline(...)` + `.bind()`/`.mount()` + `Application(pipeline)` |
| a conversation across turns | `app = Application(pipeline)` then `app.chat()` |

## A step reads its inputs and writes effects

A `@step` function declares its inputs with `Read` (or with typed parameters,
which derive them) and returns the output. The same typed parameters work in a
class step's `run()`: `T`, `Artifact[T]`, `list[T]`, `Latest[T]`, `Context`,
`Effects`, `Progress`, `CurrentRequest`, `Event`. A `Read` never wakes an
explicitly bound agent — the binding's `consumes` is the wake contract.

When `reads=` is explicit, typed artifact params missing from it are added as
**read-only inputs** automatically. `Annotated[T, When(...)]` conditions a
type; a typed input missing from explicit `reads` marks one read-only input when the agent's
consumes are derived from the step.

Prefer a returned model, `Emit`/`Ensure`/`Edit`/`Drop`/`Relate`, or
`self.progress(...)` over reaching for `Context`. Take `effects: Effects`
only when the write needs an imperative handle or a batch of conditional
effects; a single `inv: StepInvocation` parameter is the low-level integration escape
hatch, not the ordinary style.

```python
import asyncio
from pydantic import BaseModel
from reactifact import (
    Agent,
    Application,
    Artifact,
    Binding,
    Consume,
    Context,
    Emit,
    Pipeline,
    RuntimeResources,
    step,
)


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str
    score: float = 0.0


class Answer(BaseModel):
    text: str


@step(reads=Question, produces=Evidence)
async def scout(question: Question) -> Evidence:
    return Evidence(text=f"about {question.text}", score=0.9)


@step(reads=Evidence, produces=Answer)
async def answer(
    question: Question,  # read-only: not in this step's explicit reads
    evidence: Artifact[Evidence],
) -> Emit:
    return Emit(
        Answer(text=question.text.upper()),
        links=(("supported_by", evidence),),
    )


qa = Binding(
    Agent("qa", steps=[scout, answer]),
    consumes=[Consume(Question), Consume(Evidence)],
)


app = Application(Pipeline(seed_type=Question, answer_type=Answer).add(qa))

ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="hello"))
app.run_context(ctx)

answer_artifact = ctx.latest(Answer)
assert answer_artifact is not None
assert ctx.related(answer_artifact.id, "supported_by")  # provenance exists
```

`question: Question` is not in `answer`'s `reads`; with an explicit `reads=`
the typed artifact parameter is added as a **read-only input**. It feeds the
step without waking it, so `answer` fires on `Evidence`, not on the bare
`Question`. Use a typed input missing from explicit `reads` when the input must
be collected but must not wake the step.

## Scope and cross-turn history

`scope` restricts typed inputs to the trigger's correlation value. It works as a
class attribute, in the `Step` constructor, and in `@step(scope=...)`:

```python
# not-run: illustrative
@step(reads=(Question, Doc), produces=Answer, scope="query_id")
async def compose(question: Question, doc: Doc) -> Answer:
    return Answer(text=f"{question.text}: {doc.text}")
```

History is the exception: `Annotated[list[Artifact[Answer]], Unscoped()]` reads
every Answer in the session, ignoring the step's scope. Use `list[Answer]` for
data, `list[Artifact[Answer]]` for handles, and omit it from explicit `reads=` when history
is a read rather than a wake reason. `Latest[T]` composes the same way:
`Annotated[Latest[Digest], Unscoped()]`.

## Step reads vs binding consumes

`Read` is a step input; `Consume` is the binding wake contract. Both share
`artifact_type`/`condition`/`event_types`/`include_subclasses`; `Consume` adds
`wakes`/`debounce`. A `Read` describes what must exist; a `Consume` decides what
starts a run.

| Read form | Meaning |
| --- | --- |
| `Read(T)` | required input; a missing artifact is a `MissingInputError` |
| `Consume(T, wakes=False)` | read-only input: never wakes a derived agent on its own |
| `T | None` (typed param) | optional input; a missing artifact resolves to `None` |
| `Read.on_create(T)` / `on_update` / `on_stale` | narrow the input to one lifecycle event |
| `Read.after_delete(T)` | the only delete read; take `event: Event` or `trigger`, never `T` |
| `Read.by_status(T, "ready")` / `Read.by_field(T, "kind", "x")` | one-field input condition |
| `Read.where(T, Condition...)` | compound input condition |
| `Read.idempotent(T, id_of=...)` | only while the derived target id is absent |
| `Read.join(A, B, key=...)` | a correlated group of inputs |
| `Read.correlated(key=..., require=[...], forbid=[...])` | a custom correlated group |
`wakes` is not an optionality flag: optional inputs come from the signature
(`T | None`). Use `Consume(T, wakes=False)` in an explicit `reads` list for a
read-only input.


| Consume form | When it wakes |
| --- | --- |
| `Consume(T)` | a `T` is created or updated |
| `Consume(T, wakes=False)` | never wakes; feeds the agent inputs only |
| `Consume(T, debounce=True)` | collapses many events in one generation into one run |
| `Consume.on_create(T)` / `on_update` / `on_stale` / `on_delete(T)` | one lifecycle event |
| `Consume.by_status(T, "ready")` / `by_field(T, "kind", "x")` | `T` matches a field |
| `Consume.by_base(Base)` | also wake on subclasses of `Base` |
| `IdempotentConsume(T, id_of=...)` | `T` while the derived id is absent |
| `JoinConsume(A, B, key=lambda d: d.thread_id)` | artifacts of **all** listed types exist sharing a key |
| `AbsentConsume(T, absent_type=U, key=...)` | a `T` exists with **no** matching `U` |
| `CorrelatedConsume(key=..., require=[...], forbid=[...])` | a full group exists and is unblocked |

Typed-parameter annotations fine-tune either side: `Annotated[T, When(fn)]`
conditions an input, a typed input missing from explicit `reads` marks a derived read-only
input, `Annotated[T, Unscoped()]` reads across turns, and
`Scope(field, owner=Type, key=fn, aliases=(...))`/`scope=` correlates inputs.
`Read.by_field`/`by_status` build a declarative `Condition` (see
`references/consume.md`); `read.describe()` exposes the structured `ReadSpec`.

Full details and examples: `references/consume.md`.

## Effects

Every state change is compiled into one atomic patch. You express it as effects
or as a return-style instruction; both land in the same commit. `create`
returns a `Handle` you can link immediately.

| Call | Effect |
| --- | --- |
| `create(data, id=None) -> Handle` | create an artifact |
| `create_once(data, id=...)` | create unless that id exists (idempotent re-wakes) |
| `upsert(data, id=...)` | create or replace by id |
| `update(artifact, **fields)` | patch fields |
| `link(source, relation, target)` / `unlink(...)` | provenance edge |
| `delete(artifact)` | remove |
| `human.ask(text, kind=...)` / `human.resume(...)` | pause for a human (HITL); inject `human: Human` |

Return-style equivalents (preferred for short steps): `Emit` (create, or
refresh an existing id — the `upsert` form), `Ensure` (create once, by id or
`source=`/`prefix=`), `Edit`, `Drop`, `Relate`. `Ensure` is a no-op when the
artifact already exists; `Emit` refreshes it.

For outbound side effects use `outbox.act(...)`; never perform the external I/O
inside the step. `TurnContextStep` (in `reactifact.recipes.conversation`) is the
ready-made conversation artifact when several steps need the same window;
`id_prefix=`/`id_of(facts)` customize its per-turn id, `cleanup(terminal,
scope=...)` returns a `CleanupPlan`, and `scratch=True` makes
`Pipeline.validate()` warn when the per-turn artifact is never deleted.

Side-effect-only steps declare no creates honestly:

```python
# not-run: illustrative
@step(reads=Question, produces=(), deletes=(Answer,))
async def cleanup(context: Context, effects: Effects) -> None:
    for artifact in context.list_artifacts(Answer):
        effects.delete(artifact)
```

`@step(reads=Question, produces=())` is the function form. `deletes=` is
declarative (contracts show it); the runtime does not gate deletes on it. For
the common "delete this turn's scratch when the terminal artifact exists",
reuse `ScopedCleanup`/`KeyedCleanup` or `CleanupPlan` (both) from
`reactifact.recipes` instead of hand-writing the loop.

For per-request identity, `SeedRequest` (from `reactifact.recipes`) writes a
`CurrentRequest` value as an artifact; `SeedIdentity` is the `ContextVar`-based
variant.

Full details, ids and HITL: `references/effects.md`.

## Guards and stable ids

A `Guard` is a run condition, evaluated around input resolution:

| Guard | Phase | Sees | Typical use |
| --- | --- | --- | --- |
| `Guard.idempotent(key)`, `Guard.field(...)`, `Guard.event(...)`, `Guard.custom(fn)` | `pre` | `context`, `event`, `trigger` | skip before a missing input is reported |
| `Guard.ready(...)`, `Guard.has(...)`, `Guard.custom(fn, phase="post")` | `post` | the resolved `StepInvocation` | only run when the collected inputs are enough |

`@step(guard=...)` / `Step(..., guard=...)` accept one guard, a sequence
(combined with `Guard.all`) or a sync/async callable. A denial records a
`skipped_guard` decision and never raises `MissingInputError`.

`ArtifactKey` gives an id scheme a name, so a guard and the write use the same
target:

```python
# not-run: illustrative — Document/Source are your models
from pydantic import BaseModel
from reactifact import ArtifactKey, Ensure, Guard, step


class Source(BaseModel):
    id: str


class Document(BaseModel):
    source_id: str
    text: str


DocumentKey = ArtifactKey(Document, prefix="doc", field="source_id")


@step(reads=Source, produces=Document, guard=Guard.idempotent(DocumentKey))
def ingest(source: Source) -> Ensure:
    return Ensure(Document(source_id=source.id, text="…"), id=DocumentKey(source.id))
```

Do not pick by habit — each tool answers a different question:

| Goal | Use |
| --- | --- |
| write once per key, even when the step legitimately re-wakes | `ArtifactKey` + `Ensure` (or `Emit(id=...)`) |
| skip an expensive step before inputs are resolved | `Guard.idempotent(ArtifactKey)` |
| do not wake the agent for an already-produced key | `IdempotentConsume(T, id_of=...)` / `Read.idempotent(...)` |
| skip a step whose inputs are not all present yet | `Guard.ready(...)` (post) |

Full guide: `references/ids-and-keys.md` — `field=` vs `id_of=`, singleton
keys, `Read.idempotent`, `KeyedCleanup` and when not to key an artifact.

## Layout: agents first

Put public capabilities in `agents/`, one agent per file. A one-step agent is
an `@agent` function — no separate `Step` class or `steps/` folder:

```text
app/
  agents/
    router.py      # @agent: UserMsg -> *Problem
    answer.py      # @agent: Question -> Answer
  models.py
```

Keep a `Step` class or a private `_steps.py` only when one agent genuinely has
several stages, shared state, or an imperative integration. The public import
should still be the `Agent`/`@agent`, not the step.

A raw `Agent(steps=...)` wakes on the union of its steps' reads. Once you bind
it (`Binding`/`Pipeline`), the binding's explicit `consumes` owns the wake
contract. Each step owns `reads` (input) and `produces`; `Read` is the input
descriptor.

```python
# not-run: illustrative
@step(
    reads=(Read.on_create(Query), Read(Evidence)),
    produces=Answer,
)
async def handle(
    context: Context,
    query: Query,
    evidence: Evidence | None = None,
) -> Answer: ...
```

For delete-only cleanup, use `Read.after_delete(Scratch)` and take `event: Event`
in `run()` — the deleted artifact has no data to read.

For one function, prefer `@agent`:

```python
from pydantic import BaseModel
from reactifact.agent import agent


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@agent
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())
```

`answer` is an `Agent` that wakes on `Question`; mount it in a `Pipeline` or
`Runtime`. Use the explicit form when the work needs several steps:

```python
from pydantic import BaseModel
from reactifact import Agent, Binding, Consume, Pipeline, RetryPolicy, step, Application


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(reads=Question, produces=Answer)
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


QA = Pipeline(name="qa", seed_type=Question, answer_type=Answer)
QA.bind(
    Agent(
        "answer",
        steps=[answer],
        retry=RetryPolicy(max_attempts=2),
        timeout=30,
    ),
    consumes=[Consume(Question)],
)

result = Application(QA).run(Question(text="hello"))
assert result.context.latest(Answer).data.text == "HELLO"
```

- `Binding(Agent(...), consumes=[...])` owns the wake contract; the inner
  `Agent` owns steps and retry/timeout/fallback/priority policy.
- `pipeline.mount(...)` adds an `Agent`, `Binding`, `Step`, `AgentSource` or
  fragment; `pipeline.agents` is the pure work-unit list and
  `pipeline.bindings` is the wiring.
- `Application(pipeline)` + `RunConfig` own resources/budget/tracing and run;
  `app.chat(...)` reuses both for a conversation.
- An agent is a named scheduling unit, not an execution barrier: `Runtime` still schedules
  by artifact availability.

For stateful class-oriented code, `Agent` can be subclassed and `@step` applied
to its methods. The method is a step declaration, not a callable: the runtime
binds it to the instance.

```python
# not-run: illustrative
class AnswerAgent(Agent):
    name = "answer"

    def __init__(self, model: str):
        self.model = model
        super().__init__()

    @step(produces=Answer)
    async def answer(self, question: Question) -> Answer:
        return Answer(text=f"{self.model}: {question.text}")


bound = Binding(AnswerAgent("m"), consumes=[Consume(Question)])
```

Prefer `Agent(steps=[...])` + `Binding` or `@agent` for simple, stateless
agents; use the subclass form when methods need `self` state.

## Scheduling and ordering

- **Order comes from data, not edges.** `A → B` is expressed as "B consumes
  what A produces". If B must wait for a *set*, use `JoinConsume`; if it must
  wait for *absence*, use `AbsentConsume`.
- **`priority`** (lower runs earlier in a generation) and
  **`concurrency_limit`** tune scheduling but should not carry correctness —
  the fixpoint does. `Step.priority` applies when steps are mounted directly
  on a pipeline (each becomes an implicit one-step agent) or passed as
  `Runtime(steps=...)`; inside an explicit `Agent`, steps run in list order,
  and `Agent.priority` orders agents within a generation. Avoid
  relying on intra-generation order; make the dependency an artifact instead.
- **Conditional routing**: when one artifact field selects one of several
  downstream groups, use `Pipeline.branch(on=..., key=..., cases=...)`;
  `pipeline.branches` exposes each group and its possible outputs. Branch is
  routing, not a claim of producer exclusivity.
- **Idempotency**: agents may re-wake on an update. Use stable ids with
  `create_once`/`upsert` (or return-style `Ensure`/`Emit`), or gate with
  `AbsentConsume`, so a second wake is a no-op rather than a duplicate.

## Degradation at the agent boundary

When an agent's main step can fail on an external dependency, declare a fallback
instead of copying try/except into the step:

```python
# not-run: illustrative
Binding(
    Agent(
        "answer_builder",
        steps=[BuildAnswer()],
        fallback=FallbackAnswer("Не удалось собрать ответ."),
        fallback_on=(ConnectionError, TimeoutError),
    ),
    consumes=[Consume(Answer)],
)
```

The fallback itself is a small step using the return-style primitive:

```python
# not-run: illustrative
from typing import Any

from reactifact import Artifact, Ensure, step


def fallback_answer(text: str):
    @step(produces=Answer)
    async def _fallback(trigger: Artifact[Any] | None) -> Ensure:
        qid = getattr(trigger.data, "query_id", "unknown") if trigger else "unknown"
        return Ensure(Answer(query_id=qid, text=text), id=f"answer:{qid}")

    return _fallback


fallback = fallback_answer("Не удалось собрать ответ.")
```

`fallback=` accepts the returned `Step`; a closure keeps configuration out of
the artifact contract.

`fallback=` runs once after retries, in a fresh effects slot; the failed
attempt is discarded. It accepts a `Step`, not an `Agent`. `fallback_on` /
`fallback_skip` keep authz, guardrail and artifact-conflict errors from being
silently converted into a normal answer. `Chat(fallback_reply=...)` remains the
last-resort transport fallback when even the fallback step cannot answer.

## When the low-level API is justified

Use `Agent.run(event, context) -> Patch` or direct `Context` queries only
when the task is genuinely imperative:

- a third-party integration whose behaviour cannot be expressed as typed
  inputs/effects;
- a custom scheduler/transport that needs to build a `Patch` itself;
- a read pattern that is not a type or a scope (e.g. a cross-type aggregate the
  context builder already computes).

If you reach for `Context` to read a known artifact type, check first whether
`Annotated[T, ...]`, `Latest[T]`, `Unscoped()` or a `JoinConsume` expresses the
same intent. If you reach for `effects.create` in a short step, check whether a
returned model/`Emit` is enough.

## Reviewing existing agent code

Look for: mutation of `context`/`.data`; a step result read by the caller
instead of becoming an artifact; a step or agent invoked directly instead of
through `consumes`; a step and its consumer coupled by a shared global instead
of an artifact type; an agent that fires once per history artifact (missing
`Consume(wakes=False)`); duplicates on re-wake (missing stable id).

## Where to look

- `references/consume.md` — every `Read` and `Consume` form with examples.
- `references/effects.md` — every effect, ids, atomicity, HITL.
- `references/ids-and-keys.md` — `ArtifactKey`, idempotent reads/guards,
  cleanup and stable ids.
- `reactifact/references/injection.md` — registering app services and injecting
  them into steps or tools.
- `reactifact/references/pipeline-wiring.md` — contract, branches, stages and
  validation.
- `docs/en/concepts.md`, `docs/en/effects.md`, `docs/en/scheduler-semantics.md`.
