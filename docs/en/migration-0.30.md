> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.30.0

0.30 closes the 0.x authoring surface. The final split is:

- **authoring** — a `Step` declares what it reads and produces; an `Agent` is
  pure work + policy; a `Binding` carries the `Consume` wiring;
- **definition** — `Pipeline` owns the wiring, seed/answer models and branches;
- **execution** — `Application(pipeline)` validates and freezes the definition,
  then runs it with `RunConfig`; `Runtime` stays the low-level turn engine.

Everything below is a mechanical rename or a one-line rewrite.

## `Step` owns reads, `Agent` is pure work

A step no longer decides when it runs. It declares typed inputs; the binding
declares what wakes it.

Before:

```python
@step(consumes=[Consume(Question)], produces=Route, reads=Question)
async def classify(call: StepCall) -> None:
    ...
```

After — one-function agent:

```python
@agent
async def classify(question: Question) -> Route:
    return Route(kind="billing" if "invoice" in question.text else "general")
```

After — shared step inside a multi-step agent:

```python
@step(select=Question, produces=Route)
async def classify(question: Question) -> Route:
    ...


pipeline = Pipeline(seed_type=Question, answer_type=Route)
pipeline.bind(
    Agent("intake", steps=[classify, reply]),
    consumes=[Consume(Question)],
    name="intake",
)
```

`Agent` no longer owns `consumes`. `Binding` does:

```python
binding = Binding(agent, consumes=[Consume(Question)])
```

`Pipeline.bind` / `Pipeline.mount` create bindings for you.

## `Pipeline` is the authoring object and the definition

`Pipeline.__init__` takes the static contract (not runtime settings):

```python
pipeline = Pipeline(
    name="qa",
    seed_type=Question,          # primary typed input (Chat/HTTP/tool)
    seed_field="text",
    answer_type=Answer,          # primary typed output
    # extra_seed_types=[...],    # additional validation inputs
    # extra_terminal_types=[...],# additional allowed finals
    # allow_cycles=[...],        # expected loops
)
```

Wire it with methods:

```python
pipeline.bind(agent, consumes=Question)
pipeline.mount(other_agent)              # raw agent, wake from its steps
pipeline.mount(fragment)                 # PipelineFragment
pipeline.add(Binding(...))                # fluent mount
pipeline.branch(on=Route, key=..., cases={...})

with pipeline.stage("collect"):
    pipeline.mount(collector)
```

- `pipeline.agents` is the pure `Agent` list;
- `pipeline.bindings` is the scheduling wiring (`Binding`);
- `pipeline.branches` exposes conditional routing groups and their possible
  outputs;
- `pipeline.stages` is the declared stage list;
- `pipeline.seed_types` / `pipeline.terminal_types` are the combined
  primary + extra contract sets.

### `StepGroup` becomes `Agent` + `Binding`

`StepGroup`, `create_step_group` and `groups=` are gone. A `StepGroup` was
both the wake contract and the work unit; split it explicitly:

| Before | After |
| --- | --- |
| `StepGroup(...)` / `create_step_group(...)` | `Agent(...)` + `Binding(...)` |
| `groups=[...]` on `Pipeline`/`Runtime`/`Chat` | `Pipeline.bind`/`mount` (or `Runtime(bindings=...)`) |
| `StepGroup.consumes` | `Binding(..., consumes=...)` |
| `StepGroup.produces` (alias for steps) | `Agent(steps=[...])` |

`Stage` (new in 0.30) is the immutable value exposed by `pipeline.stages` and
the staged schedule.

## Constructing an `Application`

`Pipeline` owns the definition; execution settings live in `RunConfig`.

```python
from reactifact import Application
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.bind(classify, consumes=Question)

app = Application(pipeline, config=RunConfig(traces=True))

app.pipeline is pipeline      # the same definition
app.validation                # ValidationReport from construction
app.run(seed)
app.chat()
app.http()
app.as_tool()
```

`Pipeline.compile()` is gone — it never shipped in 0.25.1. Use
`Application(pipeline)`; the constructor performs the validation and freeze that
used to be a separate compile step.

Constructing an `Application` validates the contract by default, freezes the
wiring, and returns the app. `validate=False` is the escape hatch for partial/dynamic
pipelines; `strict=True` also fails on warnings.

Providers live in `RuntimeResources`: use `RunConfig(resources=RuntimeResources(llm=...))` or a `resources` factory taking a `ResourceContext`. `RunConfig.llm` is gone, and `app.daemon(seed_source=...)` is the scheduler path.

`Pipeline.validate()`, `.describe()` and `.mermaid()` stay on the definition.
`Application` delegates them to `.pipeline`.

The app type is `Application`.

## `RunConfig` and turn schedule

`RunConfig` owns resources, tracing, budget, concurrency, lifespan and trace
sampling. `Pipeline` no longer carries runtime settings.

The turn strategy is derived from the definition:

- no stages → `ReactiveSchedule`;
- `pipeline.stage(...)` → `StagedSchedule`.

`Pipeline.turn_schedule` and `Application.turn_schedule` are read-only
properties. `RunConfig.turn_schedule` and a `turn_schedule=` argument on `Application` are gone.
`Runtime(turn_schedule=...)` remains the low-level override for custom engines.

## `Runtime` is low-level

`Runtime` is no longer exported from `reactifact`:

```python
from reactifact.runtime import Runtime

runtime = Runtime(context, pipeline=PIPELINE)   # derives bindings
runtime = Runtime(context, bindings=[...])      # explicit scheduling units
```

`Runtime(pipeline=...)` accepts a `Pipeline`, not an `Application`; pass
`app.pipeline` if you have an app. `Runtime(agents=...)` remains the raw-agent
shortcut.

## `Chat`

Open the chat from the app; `Chat(pipeline=...)` also accepts either
definition kind:

```python
from reactifact import Application
app = Application(PIPELINE, ...)
chat = app.chat()              # canonical: app.pipeline + app.config + app.validation
```

`agents=`, `steps=`, `seed_type=`, `seed_field=` and `answer_type=` are
removed: the pipeline owns them. `Chat` takes `pipeline=...`, and
`quick.chat_agent(pipeline, ...)` follows the same rule. `ChatAssistant` is now
the internal `_ChatEngine` (not public).
A raw `Pipeline` is validated by default (`validate=False` skips it).
Typed resources are automatically seeds when `RunConfig.resources` is a concrete
`RuntimeResources`; for a per-turn factory pass `resource_types=[...]`.
`Chat.describe(with_memory=True)` includes the Chat-owned memory bindings;
`with_memory=False` describes only the pipeline/user wiring. `Chat` exposes
`budget`, `resources`, `turn_schedule`, `memory` and `memory_agents`.

## Branch is routing, not exclusivity

`Pipeline.branch` gates only the `on` event. It does not claim that its cases
are the only producers of an artifact.

- `pipeline.branches` exposes `on`, `cases`, `default` and per-case `outputs`;
- several agents may produce the same artifact type — that is normal in a
  reactive graph;
- `ambiguous_producer` was removed from `validate_contracts`;
- an unknown branch key with no `default` records a `branch_unmatched` runtime
  decision.

## Other renames

| Removed | Use |
| --- | --- |
| `@step(consumes=...)`, `Step.consumes` | `@step(select=...)` + `Binding(..., consumes=...)` |
| `Step.reacts_to` | `Read.on_create(...)`, `Read.on_update(...)`, `Read.on_stale(...)` |
| `Step.also_creates` | `produces=(Primary, Extra)` |
| `OnCreate` / `OnUpdate` / `OnDelete` / `OnStale` | `Consume.on_create` / `on_update` / `on_stale` / `on_delete` |
| `StepGroup`, `create_step_group`, `StepGroupSpan` | `Agent` |
| `groups=` on `Runtime`/`Pipeline`/`Chat`/`subflow`/`swarm` | `agents=` / `bindings=` |
| `Pipeline(routes=[...])` | `pipeline.branch(...)` |
| `Runtime(agents=[*route.agents(), ...])` | `Runtime(bindings=[...])` |
| `ContractReport.groups`, `GroupContract` | `ContractReport.agents`, `AgentContract` |
| `[tool.reactifact] groups` | `[tool.reactifact] agents` |
| `StepCall` | `StepInvocation` |
| `Read(T, required=False)` | `T | None`; read-only: `Consume(T, wakes=False)` |
| `Agent.produces` | `Agent(steps=...)` |
| `reactifact.commit.Read` | `CommitRead` |
| `ProduceRun` | `StepRun` |
| `RunTrace.group` | `RunTrace.agent` |
| `consume=` on `TurnContextStep` / `ScopedCleanup` | `read=` |
| `RuntimeResources(trace_truncate=...)` | `Tracer(limits=TraceLimits(max_data_chars=...))` |
| `"detail"` in HTTP error body | `error.message` |
| `MemoryStore.remember_from` | `remember_artifact` |
| `ReflectionLoop`/`PlanExecute` `.group()` / `.consumes()` | `.pipeline_bindings()` / `.pipeline()` / `.reads()` |
| `reactifact._step` module | `reactifact.agent.step` |

## What stays

`StepInvocation` remains the low-level escape hatch for imperative steps and raw
effect handling. Prefer typed parameters and return annotations for new code.

`ScenarioLab`, `Chat`, subflows and the recipes keep their roles; they
consume bindings where the runtime used to consume agents.
