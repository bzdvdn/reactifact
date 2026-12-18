> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.33.0

0.33 is the authoring-model cleanup release. **`Agent` is the unit you write
and mount**, a step's inputs come from its **typed parameters**, and `Select`
metadata in `Annotated[...]` decides which artifacts a parameter sees. The old
split between a pure work group and a separate wake wrapper is gone: one
`Agent` carries its steps, `consumes` and policy.

## `Agent` owns the wake contract

An `Agent` takes everything a group needs — steps, `consumes`, policy — and
`consumes` is mandatory in the authoring flow:

```python
from reactifact import Agent, Consume

answer = Agent(
    steps=[Scout(), Answerer()],
    consumes=[Consume(Question)],
    name="answer",
    retry=RetryPolicy(max_attempts=2),
)
pipeline.mount(answer)
```

`pipeline.agent(step, consumes=...)` / `pipeline.agent(steps=[...], consumes=...)`
creates an `Agent` and adds it; `pipeline.mount(agent)` adds an already-built
agent or fragment.

`Select`/`SelectSpec` are new in 0.33; 0.32 used `Read`/`ReadSpec`.

## Step inputs are annotations

`@step(select=...)`, `@step(select=...)`, `Step.reads` and `Step.needs` are legacy aliases; typed parameters and `select=` are canonical. Declare inputs on `run`/the function:

```python
# before
@step(select=Question, produces=Answer)
async def answer(question: Question) -> Answer: ...

# after
@step(produces=Answer)
async def answer(question: Question) -> Answer: ...
```

Use `Select` only when the default selection is not what you want:

```python
from typing import Annotated
from reactifact import Event
from reactifact._step import Select, step

@step(produces=Answer)
async def answer(
    question: Question,
    policy: Annotated[Doc, Select.by_field("kind", "policy")],
    docs: Annotated[list[Doc], Select.all()],
    history: Annotated[list[Artifact[Answer]], Select.all().unscoped()],
) -> Answer: ...

@step(produces=())
async def after_delete(
    event: Annotated[Event, Select.after_delete(Scratch)],
) -> None: ...
```

`Select.by_status`, `Select.where`, `Select.on_create`, `Select.on_update`,
`Select.after_delete` and `Select.idempotent` replace the old `Read`
forms. Set `Step.on` and leave the parameter plain.

## `Step[T]` was removed

Use the constructor-free class form with `produces` or a return annotation:

```python
class Build(Step):
    produces = (Report,)

class Compose(Step):
    async def run(...) -> Answer: ...
```

`Step(Foo)` and `@step(Foo)` remain for the constructor/decorator form: use
them when declaring the output programmatically, not as the recommended class
authoring style. For a class, prefer `produces=(Foo,)` or `run() -> Foo`.
Recipe bases such as `StatusMachine[Model]`, `TurnContextStep[Payload]` and
`WindowSummarizer[M, S]` stay generic; only `Step[Foo]` is gone.

`Latest[T]` was also removed; ambient reads use `Annotated[T, Latest()]`, which
keeps the parameter type as `T` for type checkers.

## `produces` follows the return annotation

`produces=` is optional now. `@step` and `Step` infer it from the return
annotation:

```python
@step
async def answer(question: Question) -> Answer: ...          # (Answer,)

@step
async def answer(question: Question) -> Emit[Answer]: ...    # (Answer,)

@step
async def archive(ticket: Ticket) -> Edit: ...               # ()

@step(produces=(Project, ChatReply))
async def stage(project: Project, effects: Effects) -> None: ...
```

`Emit[T]`/`Ensure[T]` are generic; `Edit`/`Drop`/`Relate` infer no creates.
Keep `produces=` for effects-based (`-> None`), `-> Patch`, and bare
`Emit`/`Ensure` returns.

## `Ask`, `Act`, `Resume` and `Handle[T]`

`Human`/`Outbox` were removed from the public API. HITL/outbox are return-style
instructions from `reactifact.interaction`:

```python
from reactifact.interaction import Act, Ask, Resume

@step
def approve(question: Question) -> Ask:
    return Ask("Deploy to production?", kind="approval")

@step
def notify(ticket: Ticket) -> Act:
    return Act("notify", key=f"notify:{ticket.id}", payload={"to": ticket.email})
```

`Ask` infers `PendingQuestion`, `Act` infers `PendingAction`, `Resume` infers no
creates. Call `.apply()` when the step needs a `Handle` before commit:

```python
@step
def approve(question: Question) -> Handle[PendingQuestion]:
    return Ask("Deploy?", id=f"ask:{question.id}").apply()
```

A returned `Handle[T]` also infers `produces` and is a no-op at apply time
(the effect is already recorded). It composes with other instructions in a
tuple/list.

## Auto-provenance follows gating inputs

`@step(provenance=...)` links created artifacts to the inputs that actually
woke the step: its trigger plus gated `Select` inputs. With `Step.on`, every
non-trigger parameter is an ambient read, not a cause, so it is not linked
automatically; add an explicit `link`/`Relate` (or `Emit(links=...)`) when it is
real evidence. A step with no gating inputs links every resolved input.

## `Read` and `ReadSpec` are gone

`reactifact/read.py` was removed. Import `Select`/`SelectSpec` instead:

```python
from reactifact._step import Select, SelectSpec, Step, step
```

`Select.describe()` returns a `SelectSpec` for contracts and UIs.

## `Consume` is the only wake contract

`Consume` on the agent decides when the group starts. It keeps
`Consume.by_field`/`by_status`, lifecycle forms, `IdempotentConsume`,
`JoinConsume` and `AbsentConsume`. `Consume(..., wakes=False)` is a legacy escape
hatch: new code leaves the type out of `consumes` and sets `Step.on` for the
step's own reaction.

Set `Step.on` and leave the parameter plain. For a value the step only needs
to read without making it part of the input set, use `Annotated[T, Latest()]`; `Select.all().unscoped()` remains the
explicit history form.

## `Step.on`: filters without per-parameter annotations

`Agent.consumes` decides what wakes the agent. A step can narrow that to a
subset with a step-level reaction filter. The canonical form is the artifact
type itself:

```python
class PolicyStep(Step):
    on = Doc
    produces = (PolicyReply,)

    async def run(self, doc: Doc, turn: TurnContext | None) -> PolicyReply:
        ...
```

`doc` is the triggering `Doc`; `turn` is a latest read because its type is not
the trigger. Set `Step.on`; when the type needs a condition or lifecycle, use `Select[T]`:

```python
on = Select[Doc].by_field("kind", "policy")
on = Select[Doc].on_create()        # same as Doc, but create-only
```

`Select[Doc]` alone is equivalent to `on = Doc`. A bare
`Select.by_field(...)` in `on` is rejected: name the type, or use `Select[Doc]`.

`on` accepts a tuple when a step reacts to several filters. Different types
are OR-ed into one wake set, so one step can cut `Doc` and `Turn` events
independently:

```python
class PolicyTurnStep(Step):
    on = (
        Select[Doc].by_field("kind", "policy"),
        Select[Turn].by_field("kind", "user"),
    )

    async def run(self, doc: Doc | None, turn: TurnContext | None) -> PolicyReply:
        ...
```

Every event matching either filter wakes the step; unsupplied parameters are
read as latest values (or `None` for `T | None`). Use a `.where(...)` condition
for an AND within one type, or put several `Select` filters into the tuple for
an OR.

`Join(...)` is the AND across types: the step runs only once every part exists
for the same correlation key.

```python
class ApprovalStep(Step):
    on = Join(
        Select[Report].by_field("kind", "report"),
        Select[Question].by_field("kind", "question"),
        key=lambda data: data.thread_id,
    )
    produces = (Approval,)

    async def run(self, report: Report, question: Question) -> Approval:
        ...
```

`Join` returns a `CorrelatedConsume`, so `Step.on` accepts it directly. Typed
parameters whose type is one of the joined parts resolve from the same group
that triggered the step; other parameters remain latest reads. No `scope=` is
needed for the joined parts. A tuple in `on` stays OR; `Join` is the AND. For
the lower-level forms, `JoinConsume`, `AbsentConsume` and `CorrelatedConsume`
remain available. `Select` on a parameter is now only about *which* artifact to
read, not about waking the step.

`Latest[T]` was removed; use the typing-friendly `Annotated[T, Latest()]` for
an ambient read. New code uses `on` plus plain reads.

## Pipeline wiring

`pipeline.bind` is gone. Use `pipeline.agent(...)` to create an agent or
`pipeline.mount(...)` for an existing `Agent`/fragment. Mounting a prebuilt
`Agent(steps=...)` without `consumes=` is a `TypeError`: the wake contract is
explicit in pipeline authoring. Raw `Step` entries may still derive triggers,
and the low-level `Runtime(steps=...)`/`Agent(steps=...)` constructor keeps the
old derivation.

## ScenarioLab takes an Application

`ScenarioLab(application)` is the only form now. Put resources, budget and
concurrency on `Application`/`RunConfig`; the lab keeps `mode=`, recording,
isolation and fault injection. The pytest `scenario_lab` fixture takes an
`Application` too.

`RunConfig.resources` accepts a zero-argument test factory
(`lambda: RuntimeResources()`) as well as the `ResourceContext` form.

## Packages

`reactifact._step` exports `Step`, `Select`, `SelectSpec`, `Join` and `step`.
`reactifact.agent` exports `Agent`, `ToolUseAgent` and `HITLToolAgent`. `from reactifact import Agent` is the canonical import; the old
`reactifact.agent` package and `@agent` decorator are gone.

## Contracts name the unit `Agent`

`ContractReport.agents` is the canonical view; the JSON key is `agents`.
`describe_contracts(agents=...)` and `create_contracts_router(agents=...)` are the
only spellings.

## `StructuredGenerateAgent` removed

Use `structured_llm` inside a normal step and return the model or an `Ensure`
with a stable id:

```python
@step(produces=Sentiment)
async def classify(question: Question, llm: LLMProvider) -> Ensure | None:
    result = await structured_llm(llm, schema=Sentiment, user=question.text)
    if result is None:
        return None
    return Ensure(result, id=f"sentiment:{question.id}")
```

## What did not change

- `Context`, artifacts, effects, provenance and the runtime protocol.
- `Application`/`RunConfig` execution settings, chat, HTTP, daemon and MCP transports.
- `Pipeline.branch`, `Pipeline.stage` and `Application.chat`.
