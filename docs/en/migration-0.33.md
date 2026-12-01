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
agent or fragment. `pipeline.bind` remains a compatibility alias.

## Step inputs are annotations

`@step(reads=...)`, `@step(needs=...)`, `Step.reads` and `Step.needs` are gone
from the documented authoring model. Declare inputs on `run`/the function:

```python
# before
@step(needs=Question, produces=Answer)
async def answer(question: Question) -> Answer: ...

# after
@step(produces=Answer)
async def answer(question: Question) -> Answer: ...
```

Use `Select` only when the default selection is not what you want:

```python
from typing import Annotated
from reactifact import Event, Select, step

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

`Select.data_only()` marks a typed input that is collected but never gates the
step (the old "read-only input"). `Select.by_status`, `Select.where`,
`Select.on_create`, `Select.on_update`, `Select.after_delete` and
`Select.idempotent` replace the old `Need`/`Read` forms.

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
woke the step: its trigger plus gated `Select` inputs. A `Select.data_only()`
input is ambient context, not a cause, so it is not linked automatically; add
an explicit `link`/`Relate` (or `Emit(links=...)`) when it is real evidence. A
step whose inputs are *all* read-only (a fan-in/compose step woken by a separate
`Consume`) links every resolved input.

## `Need`, `Read`, `NeedSpec` and `ReadSpec` are gone

`reactifact/need.py`, `reactifact/read.py` and `reactifact/step/need.py` were
removed. Import `Select`/`SelectSpec` instead:

```python
from reactifact.step import Select, SelectSpec, Step, step
```

`Select.describe()` returns a `SelectSpec` for contracts and UIs.

## `Consume` is the only wake contract

`Consume` on the agent decides when the group starts. It keeps
`Consume.by_field`/`by_status`, lifecycle forms, `IdempotentConsume`,
`JoinConsume` and `AbsentConsume`. `Consume(..., wakes=False)` is a legacy escape
hatch: new code leaves the type out of `consumes` (or uses
`Select.data_only()` for a step input) instead.

`Select.data_only()` is still collected into the step's inputs (it just does
not gate it). For a value the step only needs to read, without making it part
of the input set, use `Latest[T]` instead; `Select.all().unscoped()` remains
the explicit history form.

## Packages

`reactifact.step` exports `Step`, `Select`, `SelectSpec` and `step`.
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
- `Pipeline`/`Application`/`RunConfig`, chat, HTTP, daemon and MCP transports.
- `Pipeline.branch`, `Pipeline.stage` and `Application.chat`.
