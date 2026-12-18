> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.35.0

0.34 was an additive authoring/DX release. **0.35 is the breaking cleanup**:
`Step.on` and the remaining `Pipeline.agent(...)` builders are gone, a
`StepReaction` is the explicit per-step reaction inside a `Group`, and typed
parameters are inputs rather than a second wake contract.

The migration is mostly mechanical. Work through the sections below in order;
`CHANGELOG.md` is the complete list.

## One pipeline, one scheduling unit

`pipeline.on(trigger, step)` is still the shortest path for one step. It creates
the implicit group; you do not need to construct `Group` yourself.

```python
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")
```

Use a `Group` only when several steps share one wake contract or policy, or when
each step needs its own reaction.

## `Step.on` → `StepReaction` / `pipeline.on`

`Step.on=` was removed. For one step, move the trigger to `pipeline.on`:

```python
# before: 0.33-style Step.on
answer = Answerer(on=Question)

# after
pipeline.on(Question, Answerer(), name="answer")
```

For several steps in one group where each step reacts to a different artifact,
use `StepReaction`:

```python
from reactifact._step import Select
from reactifact._group import Group, StepReaction

start = Group(
    steps=[
        StepReaction(ClassifyTurn(), on=Question),
        StepReaction(
            FastPathAnswer(),
            on=Select[TurnIntent].when(is_fast_path),
        ),
    ],
    name="start",
)
pipeline.mount(start)
```

`group.step(step, on=...)` builds the same wiring one step at a time. The group
wake contract is the union of its reactions when `Group.on=` is omitted.

Inside a reaction the typed parameters are **reads**: the reaction replaces the
step's implicit readiness/event gate. A missing required read is a
`MissingInputError`, not a silent skip. `input_specs()` now reports those reads
as `read_only=True` and `gate_source="reaction"`.

## `Pipeline.agent/.group/.step` → `Pipeline.on`

The old fluent builders are removed:

```python
# before
pipeline.agent(answer, consumes=[Question])
pipeline.agent([scout, verify], consumes=[Document])

# after
pipeline.on(Question, answer, name="answer")
pipeline.on(Document, Group(steps=[scout, verify], name="inspect"))
```

`Group(steps=[...], on=...)` is the explicit multi-step form; `pipeline.mount`
adds a group that already has its wake contract.

## `Group(consumes=...)` → `Group(on=...)`

The constructor keyword was renamed in 0.35:

```python
Group(steps=[answer], on=Question)       # canonical
Group(steps=[answer], consumes=[...])    # TypeError with a migration hint
```

Read the wake contract from `group.on` in new code. `group.consumes` remains a
compatibility attribute for existing integrations.

## `mount` vs `on`

They are complementary:

| You have | Use |
| --- | --- |
| one step and its trigger | `pipeline.on(trigger, step)` |
| a group without `on=` | `pipeline.on(trigger, group)` |
| a prebuilt group with `on=` | `pipeline.mount(group)` |
| a fragment or a sequence | `pipeline.mount(...)` |
| a staged pipeline | `mount`/`on` inside the relevant `stage` |

`Pipeline.on` is the point-wiring API, not a replacement for `mount`.

## `Select.when` receives an `Artifact`, not `data`

The predicate now follows the new contract, matching `Condition`,
`Consume.condition` and `StepInvocation`:

```python
# before: predicate received the model data
def is_fast_path(intent: TurnIntent) -> bool:
    return intent.route == "fast"

# after: predicate receives the typed artifact wrapper
from reactifact import Artifact

def is_fast_path(intent: Artifact[TurnIntent]) -> bool:
    return intent.data.route == "fast"
```

The same change applies to `Condition.equals`/`where` and typed `Select.when`
constructors. This is the change that most often survives migration as a subtle
`AttributeError` on `.data`.

## `validate_contracts(groups=...)`

`groups=` is the canonical keyword now, matching `Pipeline.groups` and
`Runtime(groups=...)`. `agents=` remains a compatibility alias; passing both is
an error:

```python
validate_contracts(groups=pipeline.groups, seeds=[Question], terminal=[Answer])
```

`Pipeline.validate()` and `Chat.describe()` use the same path internally.

## Cycle warnings in quick local checks

A reactive graph may legitimately have cycles while the runtime bounds them with
a `Budget`. `pipeline.validate()` reports `cycle` warnings unless it sees a
budget or an explicit declaration:

```python
pipeline.validate(budget=Budget(max_seconds=60))       # production shape
pipeline.validate(allow_cycles=[TurnIntent, FinalResponse])
pipeline.validate(allow_cycles=True)                   # quick local check
```

Use `allow_cycles=True` only for a quick local check. In CI, pass the real
`budget=` or declare the expected loop types. Cycle detection is based on
step-level edges, so a group that produces an artifact and has another step
reacting to it is not a self-cycle. A separate `self_wake` warning covers the
remaining case: an explicit `Group(on=T)` that can produce `T` from an ungated
step. Add `Guard`/`Ensure` or remove that trigger; `allow_cycles=[T]` suppresses
it too.

## Compatibility names

These remain but are not the new-code default:

- `Agent` — compatibility alias for `Group`;
- `pipeline_agents` — compatibility alias for `pipeline_groups`;
- `wakes=` — advanced/internal wake predicate, not the authoring wake contract;
- `group.consumes` — compatibility read of the wake contract; prefer `group.on`.

## What was already additive in 0.34

0.34 introduced `Select.by_fields`, `Select[T].idempotent` reactions, typed
`TurnContext`, public resource-factory types and workspace-scoped
applications/traces. No migration is required for those; the 0.35 guide above
only covers the authoring cleanup.

## Where to look next

- [Providers](providers.md) — `LLMSpec`/`EmbeddingSpec` and resource lifetimes.
- [Visualization & CLI](viz.md) — `wiring()`, contracts snapshots, `--wiring`.
- [API reference](api.md) — `Group`, `StepReaction`, `Select`, `Pipeline`.
