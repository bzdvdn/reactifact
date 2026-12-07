# Migrating an existing reactifact app to 0.30

0.30 keeps the artifact model, but splits authoring from execution and removes
the remaining group-era aliases. Migrate in the order below: pipeline →
application → chat → tools/DI → tests.

This is a historical checklist. For a current app use
`migration-0.33.md`: `Agent` carries `consumes`, and a step's inputs are its
typed parameters.

If you are coming from 0.22, read the official migration guides in order:
`docs/en/migration-0.23.md`, `migration-0.24.md`, `migration-0.25.md`, then
`migration-0.30.md`. This reference is the coding checklist; the migration
guides are the source of truth for each release.

## Shortest path

```python
# 0.22-era shape (illustrative)
app = pipeline.compile(config=RunConfig(llm=provider, traces=True))
chat = app.chat(resources=lambda: build_resources())

# 0.30
app = Application(
    pipeline,
    config=RunConfig(
        resources=RuntimeResources(llm=provider),
        traces=True,
    ),
)
chat = app.chat()
```

`Pipeline` is now definition-only. `Application` owns resources, budget,
tracing and execution.

## Rename and move map

| Older reactifact | 0.30 |
| --- | --- |
| `Pipeline.run/arun/astream` | `app = Application(pipeline); app.run/arun/astream` |
| `Pipeline.compile()` / `CompiledPipeline` | `Application(pipeline)` |
| `RunConfig(llm=...)` | `RunConfig(resources=RuntimeResources(llm=...))` |
| `Chat(resources=...)` | `RunConfig(resources=...)` on the app or `Chat` |
| `Chat(llm=..., budget=..., tracer=...)` | `Chat(pipeline=..., config=RunConfig(...))` |
| `ChatAssistant` | `Chat`; the engine is internal (`_ChatEngine`) |
| `StepGroup` / `create_step_group` / `groups=` | `Agent(steps=[...])` + `Agent(..., consumes=[...])` |
| `Step.consumes` / `@step(consumes=...)` | `Agent(..., consumes=[...])`; a step declares typed inputs (0.30 called them `reads`) |
| `StepGroup.produces` | `Step.produces` / `@step(produces=...)` |
| `Daemon(pipeline, config=...)` | `app.daemon(seed_source=..., interval=...)` |
| `Runtime` from the top level | `from reactifact.runtime import Runtime` |
| `groups=` CLI config key | `agents=` |

The removed names fail loudly rather than being silently ignored; see the
`Breaking` section of `migration-0.30.md` for the full list.

## Agent owns `consumes`

Old code often put `consumes` on a step. In 0.30 the wake contract belonged to
a wrapper around the work; 0.33 merged that into one `Agent`:

```python
# old shape — do not use
class Assistant(ToolUseAgent):
    tools = [search]
    consumes = [Consume(Question)]
```

```python
from reactifact import Agent
from reactifact.consume import Consume
from reactifact.agent import ToolUseAgent

assistant = Agent(
    ToolUseAgent(system="Use search before answering.", tools=[search]),
    consumes=[Consume(Question)],
)
```

In 0.33 `Agent` is the single authoring unit: it carries the steps, the
`consumes` contract and policy. `pipeline.agent(...)` builds one;
`pipeline.mount(...)` adds an existing one. The 0.30 `Binding` name and
`pipeline.bind` are gone.

## One config, one resources slot

```python
from reactifact import Application, Budget, RunConfig, RuntimeResources

config = RunConfig(
    resources=RuntimeResources(llm=provider),
    budget=Budget(max_runs=50),
    traces=True,
)
app = Application(PIPELINE, config=config)
```

- `RunConfig.llm` no longer exists; put the provider in resources.
- A per-user/per-session factory is a field, not a `Chat` argument:

```python
config = RunConfig(
    resources=lambda ctx: build_resources(ctx.request.get("user")),
)
chat = Application(PIPELINE, config=config).chat()
```

`ResourceContext` carries `session_id`, the typed `CurrentRequest` and the
daemon `tick`. Use that explicit context — not `current_request()` — inside the
factory.

## Chat and daemon

```python
chat = app.chat(store="sessions.db", resume_pending=True)
await chat.invoke("ship it", session_id="u1")
```

`Chat` has no `resources=` or `llm=` argument in 0.30. Runtime settings live in
`RunConfig`; chat-only hooks (`store`, `memory`, `reply`, `session_state`) stay
on `Chat`.

For a scheduled app:

```python
daemon = app.daemon(seed_source=next_tick, interval=60)
await daemon.serve()
```

`Daemon(tick=...)` remains the low-level escape hatch for a custom tick.

## Tools and injection

Tools are still authored with `@tool` (or `Tool` / `FunctionTool`), and their
plain-class parameters are injected exactly like step parameters:

```python
@tool
async def get_pod(name: str, k8s: K8sClient) -> dict:
    """Read a pod; `k8s` is injected, not a model argument."""
    return await k8s.get(name)


resources = RuntimeResources(llm=provider)
resources.register(K8sClient, K8sClient())
app = Application(PIPELINE, config=RunConfig(resources=resources))
```

For ambiguous collaborators, use `Annotated[T, Inject()]` (or `Depends()`).
See `reactifact/references/injection.md` and
`reactifact-llm/references/tools.md`.

## Tests

- `ScenarioLab` still records `result.tools`, `result.llm`, `result.path` and
  provenance.
- `app.override(Type, fake)` replaces a registered resource for every app entry
  point; `TestPipeline` / `TestChat` expose the same override surface.
- If you used `groups=` in a scenario or CLI config, replace it with `agents=`
  (or `bindings=` for explicit wiring).

After upgrading, reinstall the skills so an agent does not follow the old
snapshot:

```bash
python -m reactifact skills install
# or
reactifact skills install --target both
```
