# Migrating to reactifact 0.33.0

0.33 is the authoring-model cleanup release. **`Binding` is the unit you write
and mount**, a step's inputs come from its **typed parameters**, and `Select`
metadata in `Annotated[...]` decides which artifacts a parameter sees. The old
`Agent`, `Need` and `Read` authoring layer is gone from the documented API.

## `Binding` owns the wake contract

A `Binding` now takes everything a group needs — steps, `consumes`, policy —
and `consumes` is mandatory:

```python
from reactifact import Binding, Consume

answer = Binding(
    steps=[Scout(), Answerer()],
    consumes=[Consume(Question)],
    name="answer",
    retry=RetryPolicy(max_attempts=2),
)
pipeline.mount(answer)
```

There is no `Agent` class and no `@agent`: `Binding` is the group.
`pipeline.bind(step, consumes=...)` / `pipeline.bind(steps=[...], consumes=...)`
creates a `Binding` and adds it; `pipeline.mount(binding)` adds an already-built
binding or fragment. `pipeline.add` remains a compatibility alias for old code.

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

`Consume` on the binding decides when the group starts. It keeps
`Consume.by_field`/`by_status`, lifecycle forms, `IdempotentConsume`,
`JoinConsume` and `AbsentConsume`. `Consume(..., wakes=False)` is a legacy escape
hatch: new code leaves the type out of `consumes` (or uses
`Select.data_only()` for a step input) instead.

## Packages

`reactifact.step` exports `Step`, `Select`, `SelectSpec` and `step`.
`reactifact.binding` exports `Binding`, `ToolLoop` and `HITLToolLoop`.
`reactifact.agent` and `@agent` are removed. `Binding` owns the former
`Agent` responsibilities (steps, retry, timeout, fallback, trigger matching),
so there is no second group type to learn or wire.

## Contracts name the unit `Binding`

`ContractReport.bindings` is the canonical view; the dataclass field and JSON
key `agents` remain as deprecated aliases for one release, and `AgentContract`
is an alias of `BindingContract`. `describe_contracts(bindings=...)` and
`create_contracts_router(bindings=...)` are canonical; the old `agents=`
keyword still works.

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
