---
name: reactifact-agents
description: Author reactifact agents and steps deeply — Group/Step/StepReaction/Select contracts (Consume remains advanced), Pipeline.on wiring, scope and cross-turn history, lifecycle forms (on_create, on_update, on_stale, after_delete), the advanced Select variants (idempotent, correlated, unscoped), return-style changes (Effects is the low-level escape hatch), ids and idempotency, provenance links, side-effect-only steps, triggers, priority and concurrency. Use when writing or reviewing the Group/Step/Select/change layer of a reactifact pipeline, when wiring several agents that must run in a particular order or only when a set of artifacts exists, or when an agent runs too often, too rarely, or produces duplicates. Not for model calls or prompts (`reactifact-llm`) or retrieval (`reactifact-rag`).
---

# Authoring agents and steps in reactifact

A `Step` is the unit of work. `pipeline.on(trigger, step)` wires one step and
creates its scheduling group — you do **not** need to construct a `Group` for
a single step. A `Group` is the optional bundle for **several steps** that
share one wake contract and one policy; it is mounted with
`pipeline.on(trigger, group)` or `pipeline.mount(group)`.

```python
# not-run: illustrative — answer/Question are defined below
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")
```

`@step` is the one-function shortcut; `Step` subclasses are for stateful
class-oriented code. Both wire the same way; a `Group` only earns its place when
more than one step must share the contract/policy.

| You need | Use |
| --- | --- |
| one transformation with typed inputs | `@step` + `pipeline.on(trigger, step)` |
| several steps sharing one policy | `Group(steps=[...], on=..., name=...)` + `pipeline.mount(...)` |
| steps in one group reacting to different artifacts | `StepReaction(step, on=...)` / `group.step(step, on=...)` |
| typed app-level wiring and branches | `Pipeline(...)` + `.on(...)` / `.branch(...)` |
| many agents with seed/answer models | `Pipeline(...)` + `.on(...)` or `.mount(...)` + `pipeline.to_application()` |
| a conversation across turns | `pipeline.to_application().chat()` |

## A step reads its inputs and returns changes

A `@step` function declares its inputs with `Select` (or with typed parameters,
which derive them) and returns its change. The same typed parameters work in a
class step's `run()`: `T`, `Artifact[T]`, `list[T]`, `Annotated[T, Latest()]`,
`Context`, `Progress`, `CurrentRequest`, `Event`. `Effects` and
`StepInvocation` are low-level escape hatches, not the everyday input list. A
`Select` never wakes an explicitly bound step — the agent's `consumes` is the
wake contract.

Plain annotations are the default: `T` is the latest same-scope artifact,
`list[T]` is all of them, and `T | None` is optional. `Annotated[T, Select...]`
narrows that selection (`by_field`, `by_status`, lifecycle, `idempotent`,
`unscoped`). The agent's `consumes` alone decides when the group wakes.

Prefer a returned model or `Emit`/`Ensure`/`Edit`/`Drop`/`Relate` (and
`self.progress(...)`) over reaching for `Context`. Take `effects: Effects` only
when the change needs an imperative handle, a batch of conditional writes, or a
`Patch` that the return forms cannot express. `StepInvocation` is the same kind
of escape hatch for integrations.

```python
from pydantic import BaseModel
from reactifact import Artifact, Context, RuntimeResources
from reactifact._step import Emit, step
from reactifact._pipeline import Pipeline


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str
    score: float = 0.0


class Answer(BaseModel):
    text: str


@step
async def scout(question: Question) -> Evidence:
    return Evidence(text=f"about {question.text}", score=0.9)


@step
async def answer(
    question: Question,
    evidence: Artifact[Evidence],
) -> Emit[Answer]:
    return Emit(
        Answer(text=question.text.upper()),
        links=(("supported_by", evidence),),
    )


pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, scout, name="scout")
pipeline.on(Evidence, answer, name="answer")
app = pipeline.to_application()

ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="hello"))
app.run_context(ctx)

answer_artifact = ctx.latest(Answer)
assert answer_artifact is not None
assert ctx.related(answer_artifact.id, "supported_by")  # provenance exists
```

Each `pipeline.on` is its own group, so `answer` wakes on `Evidence`, not on
every `Question`. It still reads the latest `Question` from the context as an
ordinary typed input. A type that is not in the group's `consumes` is an
input without being a wake reason.

## One step or a Group?

Start with `pipeline.on`; add a `Group` only when several steps really share
something.

**One step — no Group object.** `pipeline.on` already creates the scheduling
unit and accepts the same policy options:

```python
# not-run: illustrative
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(
    Question,
    answer,
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)
```

**Several steps share one wake contract and policy.** This is when a `Group`
earns its place:

```python
# not-run: illustrative
extract = Group(
    steps=[parse, validate],
    on=Document,
    name="extract",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)
pipeline.mount(extract)
```

`Group(steps=[...], on=...)` also lets `group.produces` describe the union of
its steps and `group.step(step, on=...)` add a step with its own reaction.

**Steps in one group need different triggers.** Use `StepReaction`; a plain
`pipeline.on` cannot give two steps different wake contracts:

```python
# not-run: illustrative
research = Group(
    steps=[
        StepReaction(scout, on=Question),
        StepReaction(verify, on=Evidence),
    ],
    name="research",
)
pipeline.on(Question, research)
```

A stateful `Step` subclass is still a single step: wire it with
`pipeline.on(Question, AnswerStep("m"), name="answer")`. Do not wrap one step
in a `Group` just to pass `retry=`/`timeout=` — `pipeline.on` accepts those.

## Scope and cross-turn history

`scope` restricts typed inputs to the trigger's correlation value. It works as a
class attribute, in the `Step` constructor, and in `@step(scope=...)`:

```python
# not-run: illustrative
@step(scope="query_id")
async def compose(question: Question, doc: Doc) -> Answer:
    return Answer(text=f"{question.text}: {doc.text}")
```

History is the exception: `Annotated[list[Artifact[Answer]], Select.all().unscoped()]`
reads every Answer in the session, ignoring the step's scope. Use `list[Answer]`
for data and `list[Artifact[Answer]]` for handles. `Annotated[T, Latest()]` composes the
same way: `Annotated[Digest, Latest(), Unscoped()]`.

## Step inputs vs the wake contract

A step's inputs are its typed parameters. `Select` is the selector used in both
places: inside `Annotated[T, Select...]` it narrows what a parameter receives;
in `on=Select[T]...` it is the group's wake contract. They are deliberately
separate: `pipeline.on(...)` decides when the group starts and which events a
step handles, and the annotated `Select` decides what a parameter receives once
the step runs. `Consume` is the advanced runtime form.

| Input form | Meaning |
| --- | --- |
| `question: Question` | latest same-scope artifact, required |
| `question: Question | None` | optional; absent resolves to `None` |
| `docs: list[Doc]` | all same-scope artifacts |
| `on = Doc` (or `Select[Doc]`) | step reaction: any Doc event; other params are reads |
| `Annotated[Doc, Select.by_field("kind", "policy")]` | one-field filter |
| `Annotated[Doc, Select.by_fields({"kind": "policy", "status": "ready"})]` | multi-field filter |
| `Annotated[Doc, Select.by_status("ready")]` | `status == "ready"` |
| `Annotated[Doc, Select.by_id("doc:42")]` | one exact artifact id |
| `Annotated[Answer, Select.by_key(AnswerKey, qid)]` | the id an `ArtifactKey` derives |
| `@step(selects={"doc": Select[Doc].by_field(...)})` | per-parameter filter by name, no `Annotated` |
| `Annotated[Doc, Select.where(...)]` | compound condition |
| `Annotated[Doc, Select.on_create()]` / `on_update()` | lifecycle |
| `Annotated[Event, Select.after_delete(Scratch)]` | delete event; take `event: Event` |
| `Annotated[Answer, Select.idempotent(AnswerKey)]` | only while the target id is absent |
| `Select[Trigger].idempotent(AnswerKey)` in `pipeline.on(...)` | react to the trigger, gated by the target id |
| `Annotated[list[Artifact[Answer]], Select.all().unscoped()]` | cross-turn history |

`@step(selects={name: Select})` (or `Step(selects={...})`) narrows individual
parameters by name without `Annotated`. It is validated at construction: an
unknown name, a collaborator/resource, a multi-type union, a `Latest()` read, or
a `Select` whose bound type differs from the annotation raises `TypeError`; a
`selects` entry and an `Annotated[..., Select]` on the same parameter conflict.
Use it when two parameters share a type; `Annotated` remains the canonical
inline form, and `select=` is the type-level contract.

Parameters **not** named in `selects` keep their normal derivation — resources
and collaborators are still injected, and other typed artifacts are read-only
inputs that must exist when the step runs (a scalar of the trigger's type still
prefers the trigger). Add them to `selects` (even as `Select[T]`) if they should
gate the step too.

`on=` remains the only wake mechanism. `Select.join(...)`/`Select.absent(...)`
express the work-flow condition; `Select[T].read_only()` keeps a type as input
without waking. `Consume` is the advanced internal form, and `Consume[T]` is
generic: `Consume(Doc, condition=lambda artifact: ...)` types the predicate as
the `Artifact[Doc]` wrapper.

`Select.when(pred)` / `Select[T].when(pred)` are constructor forms. There is no
`select.when(...)` chain: to combine conditions, build the selection with
`Select.by_fields(...)`/`Select.where(...)`; calling `.when` on an existing
selection raises with that guidance.

```python
# not-run: illustrative
from typing import Annotated
from reactifact import Event
from reactifact._step import Select, step

@step
async def handle(
    context: Context,
    query: Annotated[Query, Select.on_create()],
    evidence: Annotated[list[Evidence], Select.by_status("ready")],
) -> Answer: ...

@step(produces=())
async def after_scratch_deleted(
    event: Annotated[Event, Select.after_delete(Scratch)],
) -> None: ...
```

For non-default selection, put `Select` in `Annotated`; for the common case,
plain annotations are enough. Optionality is `T | None`; `Select` is never an
optionality flag.

## Returning changes

Every state change is compiled into one atomic patch. A normal step expresses
that change by returning it; the runtime turns the return value into the same
effects the low-level API would write.

| Return | Meaning |
| --- | --- |
| `Answer` | create the primary output (the return type is `produces`) |
| `Answer | None` | create only when there is something honest to emit |
| `tuple[Answer, Extra]` / `list[Answer]` | create several artifacts |
| `Ensure(model, id=...)` / `Ensure(model, source=trigger)` | create once by id or from a source |
| `Emit(model, id=..., links=(...))` | create or refresh by id, with explicit provenance |
| `Edit(artifact, field=...)` | patch fields of an existing artifact |
| `Drop(artifact)` | delete one artifact |
| `Relate(source, "supported_by", target)` | add a provenance edge |
| `Act(kind, key=..., payload=...)` | record an outbound intent for the dispatcher |
| `Ask(...)` / `Resume(...)` | pause for a human (HITL) |

`Ensure` is a no-op when the artifact already exists; `Emit` refreshes it.
`@step` infers `produces` from the return annotation, so `@step(produces=...)`
is only needed for `None`/`Patch`/bare `Emit` or an effects-only step. A step
that creates nothing declares `produces=()`, and `deletes=` documents its
delete contract (the runtime does not gate on it).

Side-effect-only steps still return their change:

```python
# not-run: illustrative
from reactifact._step import Drop, step


@step(produces=(), deletes=(Answer,))
def cleanup(context: Context) -> list[Drop]:
    return [Drop(artifact) for artifact in context.list_artifacts(Answer)]
```

For the common "delete this turn's scratch when the terminal artifact exists",
reuse `ScopedCleanup`/`KeyedCleanup` or `CleanupPlan` from
`reactifact.recipes` instead of hand-writing the loop.

`Effects` is the low-level escape hatch: use it when you need a `Handle` to link
before commit, a batch/conditional write assembled in a loop, or a custom
`Patch`/transport. It writes into the same atomic slot; do not take
`effects: Effects` just to create one artifact.

For outbound side effects return `Act(...)`; never perform the external I/O
inside the step. `TurnContextStep` (in `reactifact.recipes.conversation`) is the
ready-made conversation artifact when several steps need the same window;
`id_prefix=`/`id_of(facts)` customize its per-turn id, `cleanup(terminal,
scope=...)` returns a `CleanupPlan`, and `scratch=True` makes
`Pipeline.validate()` warn when the per-turn artifact is never deleted.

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
from reactifact import ArtifactKey
from reactifact._step import Ensure, Guard, step


class Source(BaseModel):
    id: str


class Document(BaseModel):
    source_id: str
    text: str


DocumentKey = ArtifactKey(Document, prefix="doc", field="source_id")


@step(guard=Guard.idempotent(DocumentKey))
def ingest(source: Source) -> Ensure[Document]:
    return Ensure(Document(source_id=source.id, text="…"), id=DocumentKey(source.id))
```

Do not pick by habit — each tool answers a different question:

| Goal | Use |
| --- | --- |
| write once per key, even when the step legitimately re-wakes | `ArtifactKey` + `Ensure` (or `Emit(id=...)`) |
| skip an expensive step before inputs are resolved | `Guard.idempotent(ArtifactKey)` |
| do not wake the agent for an already-produced key | `Select[T].idempotent(Key)` |
| skip a step whose inputs are not all present yet | `Guard.ready(...)` (post) |

Full guide: `references/ids-and-keys.md` — `field=` vs `id_of=`, singleton
keys, `Select.idempotent`, `KeyedCleanup` and when not to key an artifact.

## Layout: agents first

Put public capabilities in `agents/` (or keep `agents/` for continuity), one
agent per file. A one-step agent wraps a `@step` function:

```text
app/
  agents/
    router.py      # @step route + pipeline.on(UserMsg, route)
    answer.py      # @step answer + pipeline.on(Question, answer)
  models.py
```

Keep a `Step` subclass only when one step genuinely has several stages, shared
state, or an imperative integration. Its public wiring is still
`pipeline.on(trigger, step)`; a `Group` is only for several steps.

Every `Group` declares `on=`; that is the only wake contract. Each step
owns typed inputs (`Annotated[T, Select...]` for non-default selection) and
`produces`.

```python
# not-run: illustrative
from typing import Annotated

@step
async def handle(
    context: Context,
    query: Annotated[Query, Select.on_create()],
    evidence: Evidence | None = None,
) -> Answer: ...
```

For delete-only cleanup, annotate `event: Annotated[Event, Select.after_delete(Scratch)]`
and take `event: Event` in `run()` — the deleted artifact has no data to read.

For one function, wire the step directly:

```python
from pydantic import BaseModel
from reactifact._step import step
from reactifact._pipeline import Pipeline


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


pipeline = Pipeline(name="qa", seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")

result = pipeline.to_application().run(Question(text="hello"))
assert result.context.latest(Answer).data.text == "HELLO"
```

Use a `Group` when two steps share the same wake contract and policy:

```python
from pydantic import BaseModel
from reactifact import RetryPolicy
from reactifact._step import step
from reactifact._group import Group
from reactifact._pipeline import Pipeline


class Question(BaseModel):
    text: str


class Outline(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step
async def outline(question: Question) -> Outline:
    return Outline(text=f"1. {question.text}")


@step
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


pipeline = Pipeline(
    name="qa",
    seed_type=Question,
    answer_type=Answer,
    extra_terminal_types=[Outline],
)
pipeline.on(
    Question,
    Group(
        steps=[outline, answer],
        name="answer",
        retry=RetryPolicy(max_attempts=2),
        timeout=30,
    ),
)

result = pipeline.to_application().run(Question(text="hello"))
assert result.context.latest(Answer).data.text == "HELLO"
```

- `Group(steps=[...], on=[...], name=...)` owns the wake contract and
  the retry/timeout/fallback/priority policy shared by its steps.
- `StepReaction(step, on=...)` (or `group.step(step, on=...)`) narrows one
  step inside the group; `group.on` or the union of all reactions decides
  what wakes it. The step stays pure.
- `group.produces` is the computed union of the steps' outputs, so a group's
  contract is readable without listing its steps.
- `Pipeline.mount(...)` adds a `Group`, a raw `Step`, a source or a fragment;
  `pipeline.groups` is the wiring `Runtime` dispatches.
- `pipeline.wiring()` is the reading view: one row per step (`wake`, `gate`,
  `reads`, `produces`, `deletes`, `scope`) plus the artifact inventory.
  `T`/`T?`/`T[]` mark required/optional/list reads; `gate=implicit` means typed
  readiness still gates the step, while `select`/`reaction`/`branch` name the
  explicit source; `validate=True` (default) marks `!!`/`~` issues.
  `wiring().why(step)`, `wiring().artifact(name)`, `wiring().filter(...)`,
  `wiring().diff(...)`, `wiring().overlay(trace)` and `wiring().to_mermaid()`
  are the targeted queries; `pipeline.artifacts()` lists producers/consumers.
- `pipeline.to_application()` + `RunConfig` own resources/budget/tracing and run;
  `app.chat(...)` reuses both for a conversation.
- An agent is a named scheduling unit, not an execution barrier: `Runtime`
  still schedules by artifact availability.

### Steps with different reactions in one group

A group has one wake contract; its steps do not have to share one trigger.
`StepReaction` keeps the condition next to the group instead of on the step:

```python
# not-run: illustrative
from reactifact._step import Select
from reactifact._group import Group, StepReaction

research = Group(
    steps=[
        StepReaction(scout, on=Select[ResearchTurn].by_field("domain", "rag")),
        StepReaction(verify, on=Evidence),
    ],
    name="research",
)
```

The group wakes on the union (when `on=` is omitted and every step has a
reaction), and each step runs only when the event matches its own `on=`. Inside
the group a reaction replaces the step's implicit typed-input gate, so its
typed parameters become pure reads: a missing required one is a
`MissingInputError`, not a silent skip. `input_specs()` and contracts report
those reads as `read_only=True` with `gate_source="reaction"`. With an explicit `Group.on=`, every
reaction type must be in it; `validate()` reports a step that can never fire.
`group.step(step, on=...)` builds the same wiring one step at a time; the step
itself stays pure and can be reused in another group with a different reaction.

For stateful class-oriented code, subclass `Step` and implement `run`; the
instance carries the state and is wired like any other step.

```python
# not-run: illustrative
class AnswerStep(Step):
    def __init__(self, model: str):
        self.model = model

    async def run(self, question: Question) -> Answer:
        return Answer(text=f"{self.model}: {question.text}")


pipeline.on(Question, AnswerStep("m"), name="answer")
```

Prefer `@step` + `pipeline.on` for simple, stateless work; use a `Step`
subclass when `self` state is genuinely needed, and a `Group` only when several
steps share one policy.

## Scheduling and ordering

- **Order comes from data, not edges.** `A → B` is expressed as "B consumes
  what A produces". If B must wait for a *set*, use `Select.join(...)`; if it must
  wait for *absence*, use `Select[T].absent(...)`.
- **`priority`** (lower runs earlier in a generation) and
  **`concurrency_limit`** tune scheduling but should not carry correctness —
  the fixpoint does. `Step.priority` applies when steps are mounted directly
  on a pipeline (each becomes an implicit one-step agent) or passed as
  `Runtime(steps=...)`; inside an explicit `Group`, steps run in list order,
  and `Group.priority` orders agents within a generation. Avoid relying on
  intra-generation order; make the dependency an artifact instead.
- **Conditional routing**: when one artifact field selects one of several
  downstream groups, use `Pipeline.branch(on=..., key=..., cases=...)`;
  `pipeline.branches` exposes each group and its possible outputs. Branch is
  routing, not a claim of producer exclusivity.
- **Idempotency**: agents may re-wake on an update. Use stable ids with
  `create_once`/`upsert` (or return-style `Ensure`/`Emit`), or gate with
  `Select[T].absent(...)`, so a second wake is a no-op rather than a duplicate.

## Degradation at the agent boundary

When an agent's main step can fail on an external dependency, declare a fallback
instead of copying try/except into the step:

```python
# not-run: illustrative
pipeline.on(
    Question,
    BuildAnswer(),
    name="answer_builder",
    fallback=FallbackAnswer("Не удалось собрать ответ."),
    fallback_on=(ConnectionError, TimeoutError),
)
```

The fallback itself is a small step using the return-style primitive:

```python
# not-run: illustrative
from typing import Any

from reactifact import Artifact
from reactifact._step import Ensure, step


def fallback_answer(text: str):
    @step
    async def _fallback(trigger: Artifact[Any] | None) -> Ensure[Answer]:
        qid = getattr(trigger.data, "query_id", "unknown") if trigger else "unknown"
        return Ensure(Answer(query_id=qid, text=text), id=f"answer:{qid}")

    return _fallback


fallback = fallback_answer("Не удалось собрать ответ.")
```

`pipeline.on` carries `fallback=` for a single step; `Group(..., fallback=)`
applies the same policy when several steps share it. The fallback is a `Step`;
a closure keeps configuration out of the artifact contract.

`fallback=` runs once after retries, in a fresh effects slot; the failed
attempt is discarded. It accepts a `Step`, not an agent. `fallback_on` /
`fallback_skip` keep authz, guardrail and artifact-conflict errors from being
silently converted into a normal answer. `Chat(fallback_reply=...)` remains the
last-resort transport fallback when even the fallback step cannot answer.

## When the low-level API is justified

Use a custom `Step` that builds a `Patch` or direct `Context` queries only
when the task is genuinely imperative:

- a third-party integration whose behaviour cannot be expressed as typed
  inputs/effects;
- a custom scheduler/transport that needs to build a `Patch` itself;
- a read pattern that is not a type or a scope (e.g. a cross-type aggregate the
  context builder already computes).

If you reach for `Context` to read a known artifact type, check first whether
`Annotated[T, ...]`, `Annotated[T, Latest()]`, `Select.all().unscoped()` or a `Select.join(...)` expresses the
same intent. If you reach for `effects.create` in a short step, check whether a
returned model/`Emit` is enough.

## Reviewing existing agent code

Look for: mutation of `context`/`.data`; a step result read by the caller
instead of becoming an artifact; a step or agent invoked directly instead of
through `consumes`; a step and its consumer coupled by a shared global instead
of an artifact type; an agent that fires once per history artifact (missing
`Select[T].read_only()`); duplicates on re-wake (missing stable id).

## Where to look

- `references/consume.md` — advanced `Consume` runtime forms (authoring uses `Select`/`on=`).
- `references/effects.md` — returning changes first; `Effects`/`Patch`, ids and HITL when the high-level form is not enough.
- `references/ids-and-keys.md` — `ArtifactKey`, idempotent reads/guards,
  cleanup and stable ids.
- `reactifact/references/injection.md` — registering app services and injecting
  them into steps or tools.
- `reactifact/references/pipeline-wiring.md` — contract, branches, stages and
  validation.
- `docs/en/concepts.md`, `docs/en/effects.md`, `docs/en/scheduler-semantics.md`.
