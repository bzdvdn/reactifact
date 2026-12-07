---
name: reactifact-agents
description: Author reactifact agents and steps deeply — Group/Step/Select contracts (Consume remains advanced), scope and cross-turn history, lifecycle forms (on_create, on_update, on_stale, after_delete), the advanced Select variants (idempotent, correlated, unscoped), Effects and return-style instructions, ids and idempotency, provenance links, side-effect-only steps, triggers, priority and concurrency. Use when writing or reviewing the Group/Step/Select/effects layer of a reactifact pipeline, when wiring several agents that must run in a particular order or only when a set of artifacts exists, or when an agent runs too often, too rarely, or produces duplicates. Not for model calls or prompts (`reactifact-llm`) or retrieval (`reactifact-rag`).
---

# Authoring agents and steps in reactifact

A `Group` is a bundle of **steps** (the transformations it runs), one wake
contract and one policy. `Step`s declare their typed inputs and `produces`; an
`Group` adds `on=` and is mounted with `pipeline.on(...)` (or a prebuilt `Group` with `Pipeline.mount(group)`). The group owns
the wake contract; the steps stay pure and reusable.

```python
# not-run: illustrative — answer/Question are defined below
answerer = Group(
    steps=[answer],
    on=Question,
    name="answerer",
)
```

`@step` is the one-function shortcut; `Step` subclasses are for several
transformations or stateful class-oriented code. An agent wraps either form.

| You need | Use |
| --- | --- |
| one transformation with typed inputs | `@step` + a typed signature and return annotation |
| several steps sharing policy or `self` state | `Group(steps=[...], on=..., name=...)` |
| steps in one group reacting to different artifacts | `StepReaction(step, on=...)` / `group.step(step, on=...)` |
| typed app-level wiring and branches | `Pipeline(...).mount(...)` / `.branch(...)` |
| many agents with seed/answer models | `Pipeline(...)` + `.mount()` + `Application(pipeline)` |
| a conversation across turns | `app = Application(pipeline)` then `app.chat()` |

## A step reads its inputs and writes effects

A `@step` function declares its inputs with `Select` (or with typed parameters,
which derive them) and returns the output. The same typed parameters work in a
class step's `run()`: `T`, `Artifact[T]`, `list[T]`, `Annotated[T, Latest()]`, `Context`,
`Effects`, `Progress`, `CurrentRequest`, `Event`. A `Select` never wakes an
explicitly bound step — the agent's `consumes` is the wake contract.

Plain annotations are the default: `T` is the latest same-scope artifact,
`list[T]` is all of them, and `T | None` is optional. `Annotated[T, Select...]`
narrows that selection (`by_field`, `by_status`, lifecycle, `idempotent`,
`unscoped`). The agent's `consumes` alone decides when the group wakes.

Prefer a returned model, `Emit`/`Ensure`/`Edit`/`Drop`/`Relate`, or
`self.progress(...)` over reaching for `Context`. Take `effects: Effects`
only when the write needs an imperative handle or a batch of conditional
effects; a single `inv: StepInvocation` parameter is the low-level integration escape
hatch, not the ordinary style.

```python
import asyncio
from pydantic import BaseModel
from reactifact import Application, Artifact, Group, Context, Emit, Pipeline, RuntimeResources, step
from reactifact.consume import Consume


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


scout_flow = Group(steps=[scout], on=Question, name="scout")
answer_flow = Group(steps=[answer], on=Evidence, name="answer")

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount(scout_flow)
pipeline.mount(answer_flow)
app = Application(pipeline)

ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="hello"))
app.run_context(ctx)

answer_artifact = ctx.latest(Answer)
assert answer_artifact is not None
assert ctx.related(answer_artifact.id, "supported_by")  # provenance exists
```

`answer` is its own agent, so it wakes on `Evidence`, not on every `Question`.
It still reads the latest `Question` from the context as an ordinary typed
input. A type that is not in the agent's `consumes` is an input without being
a wake reason.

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
| `Annotated[Doc, Select.where(...)]` | compound condition |
| `Annotated[Doc, Select.on_create()]` / `on_update()` | lifecycle |
| `Annotated[Event, Select.after_delete(Scratch)]` | delete event; take `event: Event` |
| `Annotated[Answer, Select.idempotent(AnswerKey)]` | only while the target id is absent |
| `Select[Trigger].idempotent(AnswerKey)` in `pipeline.on(...)` | react to the trigger, gated by the target id |
| `Annotated[list[Artifact[Answer]], Select.all().unscoped()]` | cross-turn history |

`on=` remains the only wake mechanism. `Select.join(...)`/`Select.absent(...)`
express the work-flow condition; `Select[T].read_only()` keeps a type as input
without waking. `Consume` is the advanced internal form.

```python
# not-run: illustrative
from typing import Annotated
from reactifact import Event, Select, step

@step(produces=Answer)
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
| `Ask(...)` / `Resume(...)` | pause for a human (HITL); return the instruction from the step |

Return-style equivalents (preferred for short steps): `Emit` (create, or
refresh an existing id — the `upsert` form), `Ensure` (create once, by id or
`source=`/`prefix=`), `Edit`, `Drop`, `Relate`. `Ensure` is a no-op when the
artifact already exists; `Emit` refreshes it.

For outbound side effects return `Act(...)`; never perform the external I/O
inside the step. `TurnContextStep` (in `reactifact.recipes.conversation`) is the
ready-made conversation artifact when several steps need the same window;
`id_prefix=`/`id_of(facts)` customize its per-turn id, `cleanup(terminal,
scope=...)` returns a `CleanupPlan`, and `scratch=True` makes
`Pipeline.validate()` warn when the per-turn artifact is never deleted.

Side-effect-only steps declare no creates honestly:

```python
# not-run: illustrative
@step(produces=(), deletes=(Answer,))
async def cleanup(context: Context, effects: Effects) -> None:
    for artifact in context.list_artifacts(Answer):
        effects.delete(artifact)
```

`@step(produces=())` is the function form. `deletes=` is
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
    router.py      # @step route + Group(name="route", on=UserMsg)
    answer.py      # @step answer + Group(name="answer", on=Question)
  models.py
```

Keep a `Step` subclass only when one agent genuinely has several stages,
shared state, or an imperative integration. The public import should still be
the `Group`, not the raw step.

Every `Group` declares `on=`; that is the only wake contract. Each step
owns typed inputs (`Annotated[T, Select...]` for non-default selection) and
`produces`.

```python
# not-run: illustrative
from typing import Annotated

@step(produces=Answer)
async def handle(
    context: Context,
    query: Annotated[Query, Select.on_create()],
    evidence: Evidence | None = None,
) -> Answer: ...
```

For delete-only cleanup, annotate `event: Annotated[Event, Select.after_delete(Scratch)]`
and take `event: Event` in `run()` — the deleted artifact has no data to read.

For one function, prefer `@step` plus an agent:

```python
from pydantic import BaseModel
from reactifact import Group, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


answer_flow = Group(
    steps=[answer],
    on=Question,
    name="answer",
)
```

`answer_flow` wakes on `Question`. Mount it with
`pipeline.mount(answer_flow)` or pass the agent list to `Runtime(groups=...)`.
Use an explicit `Group(steps=[...])` when the work needs several steps or
policy:

```python
from pydantic import BaseModel
from reactifact import Application, Group, Pipeline, RetryPolicy, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step(produces=Answer)
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


QA = Pipeline(name="qa", seed_type=Question, answer_type=Answer)
QA.mount(
    Group(
        steps=[answer],
        on=Question,
        name="answer",
        retry=RetryPolicy(max_attempts=2),
        timeout=30,
    )
)

result = Application(QA).run(Question(text="hello"))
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
  `T`/`T?`/`T[]` mark required/optional/list reads, branch cases are inline,
  and `validate=True` (default) marks `!!`/`~` issues. `wiring().why(step)`,
  `wiring().artifact(name)` and `wiring().to_mermaid()` are the targeted
  queries; `pipeline.artifacts()` lists types with producers/consumers.
- `Application(pipeline)` + `RunConfig` own resources/budget/tracing and run;
  `app.chat(...)` reuses both for a conversation.
- An agent is a named scheduling unit, not an execution barrier: `Runtime`
  still schedules by artifact availability.

### Steps with different reactions in one group

A group has one wake contract; its steps do not have to share one trigger.
`StepReaction` keeps the condition next to the group instead of on the step:

```python
# not-run: illustrative
from reactifact import Group, Select, StepReaction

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
`MissingInputError`, not a silent skip. With an explicit `Group.on=`, every
reaction type must be in it; `validate()` reports a step that can never fire.
`group.step(step, on=...)` builds the same wiring one step at a time; the step
itself stays pure and can be reused in another group with a different reaction.

For stateful class-oriented code, subclass `Step` and implement `run`; the
instance carries the state and a `Group` wraps it.

```python
# not-run: illustrative
class AnswerStep(Step):
    def __init__(self, model: str):
        self.model = model

    async def run(self, question: Question) -> Answer:
        return Answer(text=f"{self.model}: {question.text}")


answerer = Group(
    steps=[AnswerStep("m")],
    on=Question,
    name="answer",
)
```

Prefer `@step` + `Group` for simple, stateless work; use a `Step` subclass
when `self` state is genuinely needed.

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
Group(
    steps=[BuildAnswer()],
    on=Question,
    name="answer_builder",
    fallback=FallbackAnswer("Не удалось собрать ответ."),
    fallback_on=(ConnectionError, TimeoutError),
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
- `references/effects.md` — every effect, ids, atomicity, HITL.
- `references/ids-and-keys.md` — `ArtifactKey`, idempotent reads/guards,
  cleanup and stable ids.
- `reactifact/references/injection.md` — registering app services and injecting
  them into steps or tools.
- `reactifact/references/pipeline-wiring.md` — contract, branches, stages and
  validation.
- `docs/en/concepts.md`, `docs/en/effects.md`, `docs/en/scheduler-semantics.md`.
