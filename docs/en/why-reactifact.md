# Why reactifact — one model from a script to an agent app

This is the design argument, not a feature list. reactifact gives you a small
Python surface — typed models, steps, a `Pipeline`, injected collaborators — and
one runtime that scales from a single script to a multi-agent service with
sessions, human pauses and observability.

No graph to draw. No imperative `Command`. No single all-purpose `TypedDict`
state. You describe data and capabilities; the runtime derives the path.

## The whole app is a `Pipeline` + `Application`

Start with a typed step and a pipeline. That is already a complete executable
program:

```python
from pydantic import BaseModel
from reactifact import (
    Agent,
    Application,
    LLMProvider,
    Pipeline,
    RunConfig,
    RuntimeResources,
    step,
)
from reactifact.providers import from_env

class Question(BaseModel):
    text: str

class Answer(BaseModel):
    text: str

@step(reads=Question, produces=Answer)
async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.bind(Agent("answer", steps=[answer]), consumes=Question)

provider = from_env()
app = Application(pipeline, config=RunConfig(resources=RuntimeResources(llm=provider), traces=True))
result = app.run(Question(text="why did costs grow in Q2?"))
```

`Pipeline` owns the definition: the typed contract, bindings, branches and
stages. `Application(pipeline)` validates that definition and freezes it; the app runs
it and `app.pipeline` stays available for introspection. The
same app can be driven in several ways:

```python
app.run(seed)                 # one request, one RunResult
await app.arun(seed)          # async form
app.http()                    # FastAPI: /run, /stream, /docs, /contracts
chat = app.chat(store="sessions.db")
await chat.invoke("and next month?", session_id="u1")
```

There is no separate “framework app” to adopt, and no rewrite when a script
becomes an HTTP service or a conversation.

## Types are the contract

A step declares what it reads and produces; its parameters and return value are
ordinary Python/pydantic models:

```python
@step(reads=(Question, Table, Policy), produces=Answer)
def answer(
    question: Question,
    table: Artifact[Table],
    policy: Artifact[Policy],
) -> Answer:
    ...
```

The runtime validates the result against `produces`, commits it as a typed
artifact and wakes the next step. `Application(pipeline)` checks that every input
has a producer or a declared seed before anything runs, and the editor/mypy see
the same models you do.

That is the practical difference from stringly-typed agent state: there are no
`state["some_key"]` lookups, no “which shape does the dict have today?”, and no
runtime-only contract hidden behind `Any`.

Inputs are inspectable too. `Read.by_field`/`Read.by_status` build a declarative
`Condition` (`status == "ready"`), `Read.where(...)` composes a tree, and
`read.describe()` returns a structured `ReadSpec`. Contracts and UIs render the
condition instead of an opaque lambda, while the step body stays free of manual
filtering.

## Injection, not globals

Steps receive their collaborators by type: the configured provider, a catalog,
a client, `Human`, `Outbox`, `Progress`, `CurrentRequest`. You register them
once on `RuntimeResources`; tests replace them without monkeypatching:

```python
@step(reads=Question, produces=Answer)
async def answer(
    question: Question,
    llm: LLMProvider,
    catalog: Catalog,
    progress: Progress,
) -> Answer:
    progress("Checking the catalog…")
    price = catalog.price(question.text)
    text = await llm.reply(user=f"{question.text}\nprice: {price}")
    return Answer(text=text or "")
```

```python
from reactifact import Application
resources = RuntimeResources(llm=provider)
resources.register(Catalog, Catalog("prices.csv"))

app = Application(pipeline, config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())       # tests, local fakes
```

It is the same idea as FastAPI dependencies, without making HTTP the centre of
the design. Tools can mark an ambiguous collaborator with
`Annotated[T, Inject()]` (or `Depends()`); steps normally need no marker at all.

The same typed route covers values that are not unique by type: two instances of
one class, a list of providers, a callable or a scalar. Give the value a
`ResourceKey` and ask for it with `Annotated[T, FromKey(KEY)]` — no wrapper
class is needed just to make it injectable:

```python
from typing import Annotated
from reactifact import FromKey, ResourceKey

PRIMARY = ResourceKey[Store]("primary")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")

store: Annotated[Store, FromKey(PRIMARY)]
providers: Annotated[list[DocumentProvider], FromKey(PROVIDERS)]
```

Plain type-based injection stays the default. A missing required service fails
with `MissingResourceError` instead of silently receiving an artifact;
`T | None` is an explicit optional dependency with an honest `None`.

## No `Command`

A graph framework often reaches for `Command(goto=...)`, conditional edges or an
interrupt/resume API when the path is not fixed. reactifact makes those cases
data:

- a binding wakes on `Consume(Type)`;
- `Pipeline.branch(on=..., key=..., cases=...)` routes an event to one case;
- `Pipeline.stage(...)` is an explicit barrier only when order is genuinely
  sequential;
- a human pause is a `PendingQuestion` artifact — `human.ask(...)` inside a
  step, then `ctx.resume(question_id, answer)` from the API (or the next `Chat`
  turn with `resume_pending=True`);
- a loop is an artifact cycle bounded by `Budget` (and declared with
  `allow_cycles` when it is expected).

There is no imperative “go to node X” instruction to keep in sync with the
state. The state is the control flow.

## No single `TypedDict` state

A typical LangGraph graph carries one shared state object (often a `TypedDict`)
through its nodes. That is convenient for a small fixed workflow, but every
node can see and mutate everything, the shape is a runtime fact, and provenance
is something you add yourself.

reactifact keeps a `Context` of **typed artifacts** instead:

| LangGraph-shaped state | reactifact |
| --- | --- |
| one shared object, often `TypedDict` | many typed artifacts, each with id/version |
| a node reads/mutates keys | a step declares typed inputs (`Artifact[T]`, `list[Artifact[T]]`) |
| shape checked by convention/tests | pydantic validation at commit + static contract check |
| “who changed this?” via logs | provenance relations built into the commit |
| every node sees the whole state | each step sees only what it declared |
| parallel writes need reducers/coordination | several producers of one type are normal |

That does **not** mean “never use one model”. If your domain really is one
document, model it as one artifact. The difference is that the runtime does not
force every step to carry the whole world, and it can give each artifact its own
version, identity and history.

It also makes branch/merge and replay practical: `context.branch()` forks a
typed state, `merge()` brings it back, and `diff()`/`checkout()` work on
artifacts rather than on an opaque dictionary.

## Effects, not mutation

A step does not mutate shared state in place. It returns a typed result or
writes an `Effects` handle; the runtime compiles the whole set into one atomic
patch — all of it lands, or none of it does.

```python
@step(reads=Doc, produces=Answer)
def answer(doc: Doc, effects: Effects) -> Answer:
    evidence = effects.create(Evidence(text=doc.text))
    answer = effects.create(Answer(text=doc.text), links=(("supported_by", evidence),))
    return answer
```

`human.ask(...)`, `outbox.act(...)` and progress announcements are effects too.
Because the patch is committed with its reads/writes/relations, replay and
provenance do not depend on a separate logging layer.

## One model, any size

The point is not that every app needs every feature. The point is that the same
primitives cover the small and the large case:

| Need | Same building blocks |
| --- | --- |
| a script or job | `@step` + `Pipeline` + `Application(pipeline).run()` |
| an HTTP service | the same app + `app.http()` / `app.router()` |
| a conversation | the same app + `app.chat(store=...)` |
| several agents | `Agent` + `Binding` + `Pipeline.bind`/`mount` |
| routing by a field | `Pipeline.branch(on=..., key=...)` |
| strict ordering | `Pipeline.stage(...)` |
| RAG / tools | recipes + `@tool` + typed sources |
| human approval | `human.ask` + `PendingQuestion` |
| long-lived sessions | `SessionStore` + replay |
| evaluation / operations | `ScenarioLab`, traces, metrics, online eval |

There is no “simple mode” that later has to be replaced by an “advanced mode”.
A one-step pipeline is still a pipeline; adding an agent, a branch or a session
does not change the model.

## Everything in one place

A common agent stack is several products glued together: a graph runtime, a
separate tracing service, an eval harness, a vector database, a scheduler and a
thin app layer. reactifact ships the pieces as one library with one data model:

| Layer | What is in the box |
| --- | --- |
| **Agents** | `Step`/`@step`, `Agent`, `Binding`, `Pipeline`; reactive scheduling, branches, stages |
| **Tools & interop** | `@tool`, tool loops, MCP client/server, A2A (optional extras) |
| **Sessions & chat** | `SessionStore`, `Chat`, streaming/history, HITL turns |
| **Traces & metrics** | `Tracer`/`TraceStore`, spans, reads/writes, LLM/tool calls, dashboard, OTLP/Langfuse, metrics |
| **Evaluation** | `ScenarioLab`, `Dataset` + deterministic metrics + LLM judges, online eval, `reactifact check` |
| **Knowledge** | optional `reactifact.knowledge`: connectors → chunks → hybrid retrieval → indexes (SQLite/Qdrant/…), `IndexSource` |
| **Durability & replay** | commits, checkpoints, `SessionStore`, `replay`, `branch`/`merge`, deterministic `context_hash` |
| **Safety & control** | budgets, retries, guardrails, authz, quotas, HITL |
| **Transports** | CLI, FastAPI, daemon, MCP, A2A; `app.http()`, `app.chat()` |

They share the same `Context`, artifacts, outcomes and config, so a trace from a
chat turn is the same run an eval scores, and a scenario is the same pipeline you
serve. Optional pieces (FastAPI, Postgres, Qdrant, MCP, A2A) are extras and are
imported lazily, so the core stays dependency-light.

The point is not that every feature is mandatory; it is that when you need the
next one, you do not adopt a second framework or re-instrument the app.

The app already carries the transports, so turning a pipeline into a chat app or
a scheduled job is a method call, not a rewrite:

```python

chat = app.chat(store="sessions.db")
chat.http()                       # sessions + SSE + history + traces

http = app.http()                 # typed /run, SSE /stream, /docs
app.daemon(seed_source=next_tick, interval=60).serve()
```

The same pipeline can also be exposed as an MCP tool, a CLI command or a
background daemon; `reactifact.quick` remains the one-call on-ramp for small
scripts.

## What you get

| Property | In practice |
| --- | --- |
| **Typed state** | `Claim`, `Evidence`, `Answer`, `Calculation` — schemas, not message strings |
| **Provenance** | every derived artifact links to its inputs; an answer is auditable without reading the prompt |
| **Versioned history** | every run is a commit: `diff`, `at`/`checkout`, `branch`, three-way `merge`, deterministic replay |
| **Reactive scheduling** | the next step follows from artifacts that exist, not from edges you redraw |
| **Determinism where it matters** | calculations stay in code; the LLM reasons and writes |
| **Production controls** | budgets, retries, guardrails, authorization, human approval and quotas are runtime features |
| **Observability** | traces, spans, tool calls, token/cost stats, metrics, online evaluation |
| **Testability** | `ScenarioLab`, `FakeLLM`, record/replay, `test_client()` |
| **Thin app layer** | `Pipeline`, `Application`, `Chat`, `@tool`; no framework app |
| **No lock-in** | dependency-light core; FastAPI/Postgres/MCP/vector stores are optional extras |

## The graph still exists — you just do not draw it

There is always a dependency graph underneath: steps are nodes, reads and
committed artifacts are edges, and the runtime walks it. The difference is
**authorship**. A graph framework asks you to write the edges; reactifact
derives them from typed step inputs and the artifacts that actually exist, so
they cannot drift from the code.

When a workflow really is fixed, express it with stages/branches and keep going.
The claim is “no graph to draw”, not “no graph”.

## When reactifact is not the answer

- **A truly fixed script.** If the sequence never depends on the data, a plain
  function is simpler than any agent framework.
- **A managed platform today.** reactifact is a library: no hosted execution,
  no admin UI, no enterprise support contract.
- **A large pre-built ecosystem.** LangGraph and CrewAI have more integrations
  and more production stories; reactifact is deliberately small and code-first.
- **No interest in determinism, provenance or audit.** If “the model figured it
  out” is enough, the ceremony is not buying you anything.

Everything else — assistants that gather evidence, verify claims, calculate,
respect budgets, ask humans and can be audited later — is the case reactifact is
built for.
