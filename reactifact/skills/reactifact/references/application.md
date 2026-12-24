# Application assembly and lifecycle

A reactifact app has three layers:

- `Flow` — the definition: typed inputs, ports, nodes and terminals;
- `Application` — the runnable app from `flow.compile(...)`: resources, budget,
  tracing, transports;
- `Chat` / `Daemon` — facades over an `Application`, when you need sessions or
  a scheduler.

`RunConfig` is the only runtime settings object. `RuntimeResources` is the
dependency bag.

## Canonical assembly

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text)


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)

resources = RuntimeResources()
# resources.register(Catalog, Catalog(...))  # see injection.md

config = RunConfig(resources=resources, traces=True)
app = flow.compile(config=config)

result = app.run(Question(text="hello"))
```

`flow.compile()` validates the static contract and freezes the wiring by
default. `validate=False` is for a deliberately partial/dynamic graph;
`strict=True` also rejects warnings. `Application` remains the low-level
constructor when you already have an `Application` or a pre-built definition.

## `RunConfig` fields

| Field | Meaning |
| --- | --- |
| `resources` | a `ResourcesSpec`: a static `RuntimeResources`, a `ResourceContext -> RuntimeResources` factory, or a zero-arg factory |
| `budget` | per-run `Budget` defaults |
| `tracer` | one tracer or a list of tracers |
| `traces` | `True`, a path, or a `TraceStore` |
| `trace_sample` | sampling policy for traces |
| `max_concurrency` | runtime concurrency |
| `isolate_errors` / `on_agent_error` | keep one agent failure from aborting the turn |
| `lifespan` | app-wide async context manager yielding `RuntimeResources`; enter `async with app` |
| `drain_unmatched_events` | drop pending events no agent can consume after a completed turn (default `True`); `False` keeps them for debugging; `drain_expected=[T, ...]` adds normal-drain types (pipeline seeds/terminals and group `produces` are automatic) |
| `post_turn` | sync/async `(context)` hook after the schedule and before the final save — use it instead of abusing `reply` for cleanup |

A static resource instance is caller-owned unless the app created it. A
factory receives a `ResourceContext` (`session_id`, typed `request`, `tick`) and
owns each instance it returns; `Application` / `Chat` / `Daemon` close the
per-run/per-turn result. A zero-arg factory is equivalent to the
`ResourceContext` form when it does not need the context.

`lifespan` and `resources` are **not layered**: use `lifespan` for one app-wide
`RuntimeResources`, or a `resources` factory for fresh per-run/per-turn
instances. If both are set, the factory is used for runs; the lifespan result is
not merged into it. For a process-level service plus per-turn clients, capture
the shared service in the factory closure and close it in your transport
lifespan (see `injection.md`).

## Running

```python
app.run(seed)                  # sync, one RunResult
await app.arun(seed)           # async
async for event in app.astream(seed): ...

app.run_context(ctx)           # prepared/restored Context
await app.arun_context(ctx)
await app.astream_context(ctx)

app.answer(seed)               # typed answer_type
await app.aanswer(seed)
```

`app.last_result` / `app.last_context` expose the most recent run. For a custom
engine use `app.runtime(context, ...)`; normal app code should not import
`Runtime`.

## Transports

```python
http = app.http()                       # FastAPI: /run, /stream, /docs, /contracts, /traces
router = app.router()                   # mount under another FastAPI app
chat = app.chat(store="sessions.db")    # Chat facade
daemon = app.daemon(seed_source=next_tick, interval=60)
tool = app.as_tool(name="ask")          # MCP/tool loop
client = app.test_client()              # isolated in-memory test app
```

`app.chat()` shares the app validation, tracer, trace store and overrides.
Chat-only hooks (`store`, `memory`, `reply`, `session_state`,
`resume_pending`) stay on `Chat`; runtime settings stay in `RunConfig`.
`await chat.session("u1")` returns a read-only `SessionView` with
`.context`/`.checkpoints()` for tests; it does not call the resource factory.

## Knowledge ingestion is not a transport

If the app owns a document corpus, keep ingestion out of the request path:
build one pipeline in the composition root for `IndexSource` queries, put the
pipelines/registry in `knowledge/`, and run ingestion from a worker/CLI
(`run_specs_sync` or `reactifact knowledge sync`). Mount the operator page with
`app.http(knowledge=(docstore, index, ledger))` or
`create_knowledge_router(...)`. See `reactifact-knowledge` and
`docs/en/knowledge.md#putting-it-in-an-app`.

`app.as_tool()` requires typed inputs/outputs on the Flow; `create_mcp_server` from
`reactifact.mcp` can expose that tool over MCP (optional `mcp` extra).

## Lifecycle and ownership

```python
async with app:
    await app.arun(seed)
# or, when the app was not entered as a context manager:
await app.aclose()
```

- `async with app` enters `RunConfig.lifespan` when configured and closes the
  trace store on exit.
- A `Chat` created by `app.chat()` inherits the **Application** lifecycle: enter
  `async with app` (or the FastAPI lifespan), not `async with chat`. A raw
  `Chat(flow=...)` / `Chat(pipeline=...)` with its own `RunConfig.lifespan` still owns its own
  `async with chat`.
- `await app.aclose()` closes the trace store and resources the app owns.
- Static resources passed by the caller are not closed implicitly; close them
  at real shutdown, or let a lifespan own them.
- Per-run factory resources are closed by `Application` after the run; `Chat`
  closes per-turn factory resources after each turn.
- A completed turn drains events that no node can consume, then saves the
  at-rest queue. `RunConfig(drain_unmatched_events=False)` keeps them for
  debugging; `post_turn(context)` runs after the drain and before the save.

`app.close()` only closes the trace store; use `await app.aclose()` for
resources.

`flow.validate()` checks the declared Flow graph: reachability from inputs,
dead outputs, cycles and `uncleaned_scratch` (scratch artifacts without a
cleanup builder).

## Overrides and invocation identity

```python
app.override(Catalog, FakeCatalog())     # tests/local fakes
app.clear_overrides()
```

The override applies to `run`, `chat`, HTTP and tool entry points. For
retry-safe runs, pass an `Invocation`:

```python
from reactifact import Invocation

inv = Invocation.new(idempotency_key="request-42", scope="user:alice")
result = app.run(seed, invocation=inv)
```

HTTP `Idempotency-Key` and `Chat.invoke(..., invocation=...)` use the same
record: a completed key replays, a running key gets `409`, a reused key with a
different body gets `422`.

## HITL

Inside a Flow node, return `Human[AnswerModel](question, kind=...)` to create a
`PendingQuestion` and pause; the answer bridges to an `AnswerModel` artifact.
Outside the node, resume it explicitly:

```python
ctx.resume(question_id, "yes")
```

With `Chat`, the next user message can be the answer:

```python
chat = app.chat(store="sessions.db", resume_pending=True)
await chat.invoke("ship it")
await chat.invoke("yes")
```

`Chat` reports `{"waiting": True, "question": {...}}` until the question is
answered. There is no separate HITL endpoint.

## Validation before transport

```python
report = flow.validate()
if not report.ok:
    print(report.render())

# Registered pydantic services are not artifact inputs:
report = flow.validate(resource_types=[Settings])

app = flow.compile(resource_types=[Settings])   # validates by default
app.validate()                                  # delegates to the flow
flow.describe()                                 # contract + JSON Schemas
flow.wiring()                                   # declared wiring
flow.mermaid()                                  # declared topology
```

The CLI equivalents are `reactifact validate`, `reactifact graph`,
`reactifact contracts` and `reactifact check`.
