# Upgrading an existing app to reactifact 0.33

0.33 is the authoring-model cleanup. The unit you write and mount is an
`Agent`; a step's inputs are its typed parameters; `Select` metadata in
`Annotated[...]` chooses which artifacts a parameter reads. The full guide is
`docs/en/migration-0.33.md`.

## `Agent` owns the wake contract

`Agent` takes steps, `consumes` and policy together. Mount a finished agent, or
let `pipeline.agent(...)` build one:

```python
from reactifact import Agent, Pipeline
from reactifact.consume import Consume

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.agent(Answerer(), consumes=[Consume(Question)], name="answer")
pipeline.mount(
    Agent(steps=[Scout(), Answerer()], consumes=[Consume(Question)], name="answer")
)
```

`pipeline.bind` is gone. Mounting a prebuilt `Agent(steps=...)` without
`consumes` raises `TypeError`; the low-level `Runtime(steps=...)` constructor
may still derive triggers.

## Typed inputs are canonical

`@step(select=...)`, `@step(select=...)` and the matching constructor arguments
are legacy aliases. Put inputs in the signature and keep `produces` for the
create set:

```python
from reactifact import step

# before
@step(select=Question, produces=Answer)
async def answer(question: Question) -> Answer: ...

# after
@step(produces=Answer)
async def answer(question: Question) -> Answer: ...
```

`Select` is new in 0.33; 0.32 used `Read`/`ReadSpec`, which are gone. Use
`Select` only when the default selection is not what you want:

```python
from typing import Annotated

from reactifact import Artifact, Event, Select, step

@step(produces=Answer)
async def answer(
    question: Question,
    policy: Annotated[Doc, Select.by_field("kind", "policy")],
    history: Annotated[list[Artifact[Answer]], Select.all().unscoped()],
) -> Answer: ...

@step(produces=())
async def after_delete(
    event: Annotated[Event, Select.after_delete(Scratch)],
) -> None: ...
```

`select.describe()` returns a `SelectSpec` for contracts and UIs.

## `Step.on` narrows a step's reaction

The agent's `consumes` decides when the group wakes. A step can narrow that to
one artifact type with `on = Model`, or to a filtered/lifecycle event with
`Select[Model]`:

```python
from reactifact import Select, Step

class PolicyStep(Step):
    on = Select[Doc].by_field("kind", "policy")
    produces = (PolicyReply,)

    async def run(self, doc: Doc, turn: TurnContext | None) -> PolicyReply: ...
```

A tuple in `on` is OR across filters; `Join(...)` is AND across artifact types
sharing one correlation key. Other typed parameters are plain reads. A bare
`Select.by_field(...)` in `on` is rejected because it has no type.

## Removed authoring forms

- `Step[T]` is gone. Use `class Build(Step): produces = (Report,)` or a
  `run() -> Report` annotation. `Step(Foo)` and `@step(Foo)` remain for the
  constructor/decorator form.
- `Latest[T]` is gone. Ambient reads use `Annotated[T, Latest()]`, which keeps
  the parameter type as `T` for type checkers.
- `Human`, `Outbox`, `StructuredGenerateAgent` and `Binding` are gone from the
  public API. HITL/outbox are return instructions from
  `reactifact.interaction`: `Ask`, `Act`, `Resume` (and `Handle[T]` when the
  step needs the handle before commit).
- `reactifact.read` and `Read`/`ReadSpec` are gone; import `Select`/`SelectSpec`.
- `@agent` is gone. Import `Agent` from `reactifact`; `ToolUseAgent` and
  `HITLToolAgent` are exported by `reactifact.agent`.

## `produces` follows the return annotation

`produces=` is optional. `@step`/`Step` infer it from the return annotation:
`Answer` and `Emit[Answer]`/`Ensure[Answer]` create, while `Edit`/`Drop`/
`Relate` create nothing. Keep `produces=` for effects-only (`-> None`),
`-> Patch`, and bare `Emit`/`Ensure` returns.

## Transports and contracts

- `ScenarioLab(application)` is the only form; resources, budget and
  concurrency live on `Application`/`RunConfig`.
- `RunConfig.resources` also accepts a zero-argument factory
  (`lambda: RuntimeResources()`).
- `ContractReport.agents`, `describe_contracts(agents=...)` and
  `create_contracts_router(agents=...)` are the only spellings.

## Check before finishing

- [ ] Every mounted `Agent` has explicit `consumes`.
- [ ] No `Step[T]`, `Latest[T]`, `Read`/`ReadSpec`, `pipeline.bind`,
      `Human`/`Outbox` or `StructuredGenerateAgent`.
- [ ] Inputs are typed parameters; `Select` appears only where the default is
      wrong, and `Step.on` names a type.
- [ ] `ScenarioLab` receives an `Application`.
- [ ] `pytest`, `mypy`, `ruff check` and `reactifact validate` pass.
