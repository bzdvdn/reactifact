# Inputs and consumes reference

Two layers share selector fields but answer different questions:

- **`Select`** — metadata in `Annotated[T, Select...]`: which artifacts a step
  parameter sees and whether it gates the step. It never wakes an agent.
- **`Consume`** — what wakes an agent (`Group`/`Pipeline`) and what inputs
  it contributes.

Choose deliberately:

| Need | Use |
| --- | --- |
| wake a step on one type, read the rest | `on = T` (or `Select[T]...`); every other parameter is a read |
| gate only when a value matches | `Consume.by_field`/`by_status` on the agent, `Select.by_field`/`by_status` on a step |
| filter a step input | `Annotated[T, Select.by_field(...)]`, `Select.by_fields({...})`, `Select.by_id(...)`, `Select.by_key(Key, ...)`, `Select.where(...)` |
| require a stable target id to be absent | `Annotated[T, Select.idempotent(...)]` / `IdempotentConsume` |
| require several correlated artifacts | `JoinConsume` on the agent |

## Step inputs: `Annotated[..., Select...]`

| Form | Meaning |
| --- | --- |
| `param: T` | required input; a missing artifact is a `MissingInputError` |
| `param: T | None` | optional input; a missing artifact resolves to `None` |
| `param: list[T]` | every matching same-scope artifact |
| `pipeline.on(T, step)` | the step wakes on `T`; other typed params are reads |
| `Annotated[T, Select.on_create()]` / `on_update()` | one lifecycle event |
| `Annotated[Event, Select.after_delete(T)]` | the delete read; take `event: Event` |
| `Annotated[T, Select.by_status("ready")]` / `by_field("kind", "x")` | one-field input condition |
| `Annotated[T, Select.by_id("doc:42")]` | one exact artifact id |
| `Annotated[T, Select.by_key(Key, ...)]` | the id an `ArtifactKey` derives |
| `Annotated[T, Select.where(...)]` | compound input condition |
| `@step(selects={"param": Select[T]...})` | per-parameter filter by name; validated at construction |
| `Annotated[T, Select.idempotent(T, id_of=...)]` | only while the derived target id is absent |
| `Annotated[list[Artifact[T]], Select.all().unscoped()]` | cross-turn history |

Optionality comes from the annotation (`T | None`); `Select` is not an
optionality flag. `Select.by_field`/`by_status` build a declarative `Condition`,
not an opaque lambda. `select.describe()` returns a `SelectSpec` with `mode`,
`events`, `unscoped`, `idempotent`, `after_delete`, `condition` and
`condition_data`, which contracts and UIs can render.

```python
# not-run: illustrative
from typing import Annotated
from reactifact import Event
from reactifact.selector import Condition
from reactifact._step import Select, step

@step
async def handle(
    query: Annotated[Query, Select.on_create()],
    evidence: Evidence | None = None,
) -> Answer: ...

@step(produces=())
async def after_scratch_deleted(
    event: Annotated[Event, Select.after_delete(Scratch)],
) -> None: ...
```

For a compound condition:

```python
# not-run: illustrative
from typing import Annotated
from reactifact.selector import Condition
from reactifact._step import Select

ready = Annotated[
    Report,
    Select.where(
        Condition.equals("status", "ready"),
        Condition.not_(Condition.in_("kind", ["draft", "tmp"])),
        Condition.exists("reviewer"),
    ),
]
```

## Group wake-ups: `Consume`

`T` fires when a `T` is created or updated.

```python
# not-run: illustrative
from reactifact.consume import Consume

Consume(Question, condition=lambda a: len(a.data.text) > 0)
Select[Report].by_status("approved")          # Report.status == "approved"
Select[Ticket].by_field("severity", "high")   # Ticket.severity == "high"
Select[ChatMessage].subclasses()                   # also subclasses
```

`wakes=False` feeds the agent inputs without making it run:

```python
# not-run: illustrative
on= [
    Evidence,               # wake: run when evidence exists
    Select[Question].read_only(),  # input only: don't run per question
]
```

`debounce=True` collapses many same-generation events into one run — a fan-out
creating five `Evidence` artifacts wakes once. Need `context.list_artifacts(T)`
for the full set rather than relying on `trigger` for "what changed".

## Lifecycle forms

`T` covers create + update. Narrow it with the lifecycle classmethods;
the old `OnCreate`/`OnUpdate`/`OnDelete`/`OnStale` classes are removed.

```python
# not-run: illustrative
from reactifact.consume import Consume

Select[T].on_create()   # only a new id
Select[T].on_update()   # only an existing id / changed data
Select[T].after_delete()   # deleted; use event/trigger, the data is gone
Consume.on_stale(T)    # a recorded dependency got a newer version
```

The step-side equivalents are `Select.on_create`, `Select.on_update`,
`Select.on_stale` and `Select.after_delete`.

## Scope and history

A step `scope` (class attribute or `@step(scope=...)`/`Step(..., scope=...)`)
filters typed inputs to artifacts carrying the trigger's correlation value.
`Scope("query_id", aliases=("turn_id",))` accepts a renamed field: the primary
field wins, and the alias fallback emits a warning. `Annotated[T, Select.all().unscoped()]`
opts one parameter out of that filter, which is how a step reads history across
turns:

```python
# not-run: illustrative
from typing import Annotated
from reactifact import Artifact
from reactifact._step import Latest, Select, Unscoped

async def run(
    question: Question,
    answers: Annotated[list[Artifact[Answer]], Select.all().unscoped()],
    digest: Annotated[Digest, Latest(), Unscoped()],
    # read history without waking on every Answer:
    # Annotated[list[Artifact[Answer]], Select.all().unscoped()]
) -> None: ...
```

Use `list[T]` for data, `list[Artifact[T]]` for handles.

## Joining several artifacts

`Join(...)` (a step-level `on` AND), `Select.join(...)` (step input) and
`Select.join(...)` (agent wake) fire once artifacts of every listed type exist
sharing a correlation key, and feed all of them as inputs:

```python
# not-run: illustrative
from reactifact._step import Join, Select
from reactifact.consume import JoinConsume

# step-level AND: waits for both types of one key
class Approval(Step):
    # wired with pipeline.on(Join(...), Approval())
    async def run(self, report: Report, question: PendingQuestion) -> ...:
        ...

# step input
Select.join(
    Report,
    PendingQuestion,
    key=lambda d: d.thread_id,
    part_conditions={PendingQuestion: lambda d: d.answered},
)

# agent wake-up
on= [
    Select.join(
        Report,
        PendingQuestion,
        key=lambda d: d.thread_id,
        part_conditions={PendingQuestion: lambda d: d.answered},
    ),
]
```

## Firing only in the absence of something

`Select[T].absent(U, key=...)` fires for a `T` that has no matching
`U` — the declarative form of "don't do this twice":

```python
# not-run: illustrative
from reactifact.consume import AbsentConsume

# file a ticket for a thread that has none yet
on= [
    Select[Escalation].absent(HelpdeskTicket, key=lambda d: d.thread_id),
]
```

Unlike `JoinConsume`, it only reacts to `T`'s own events (deleting a `U` does
not re-fire it).

## Both at once

`Select.correlated(...)`/`CorrelatedConsume` unifies the two: fire when every
`require` type is present for a key **and** no `forbid` type is:

```python
# not-run: illustrative
from reactifact._step import Select

Select.correlated(
    key=lambda d: d.thread_id,
    require=[Report, PendingQuestion],
    require_conditions={PendingQuestion: lambda d: d.answered},
    forbid=[HelpdeskTicket],
)
```

`key` receives an artifact's `.data`. `require_conditions`/`forbid_conditions`
filter candidates of one type (e.g. only an *answered* question completes the
group; only a *sent* notification blocks it).

## Typed-parameter sugar

Annotate `run()`/`@step` parameters directly: `Question`, `list[Question]`,
`Question | None`, `Artifact[Question]`, `Annotated[Question, Latest()]`. Add
`Annotated[T, Select...]` only when the default selection is not what you want
(`by_field`, lifecycle, `idempotent`, `unscoped`). The agent's
`consumes` remains the only wake contract; a step parameter that is not in it is
still an input, just not a wake reason.
