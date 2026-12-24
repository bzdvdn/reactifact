# Why reactifact — one model from a script to an agent app

This is the design argument, not a feature list. reactifact gives you a small
Python surface — typed models, a `Flow` of typed ports and nodes, injected
collaborators — and one runtime that scales from a single script to a multi-agent
service with sessions, human pauses and observability.

No imperative `Command`. No single all-purpose `TypedDict` state. Your `Flow`
is a graph — but its vertices are typed Python nodes and its edges are typed
artifact ports and stages, so the runtime derives dispatch from state instead of
from hand-written edges.

## The whole app is a `Flow` + `Application`

Start with typed artifacts, a Flow and one node. That is already a complete
executable program:

```python
from pydantic import BaseModel
from reactifact import Flow, LLMProvider, RunConfig, RuntimeResources


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)

app = flow.compile(
    config=RunConfig(resources=RuntimeResources.from_env(), traces=True)
)
result = app.run(Question(text="why did costs grow in Q2?"))
```

`Flow` owns the definition: typed inputs/outputs, ports, nodes, stages and
recipes. `flow.stage(...)` groups nodes into ordered execution phases with
quiescence barriers and optional re-entry; `flow.compile()` validates that
definition and freezes it; the `Application`
runs it and stays available for introspection. The same app can be driven in
several ways:

```python
# not-run: illustrative — app is from the snippet above
app.run(seed)                 # one request, one RunResult
await app.arun(seed)          # async form
app.http()                    # FastAPI: /run, /stream, /docs, /contracts
chat = app.chat(store="sessions.db")
await chat.invoke("and next month?", session_id="u1")
```

There is no separate “framework app” to adopt, and no rewrite when a script
becomes an HTTP service or a conversation.

## Types are the contract

A node declares typed inputs and a return annotation; both are ordinary
Python/Pydantic models:

```python
from reactifact import Artifact, Flow, Linked, SUPPORTED_BY
from reactifact.recipes import add_materialize_doc


def answer(
    question: Question,
    table: Artifact[Table],
    policy: Artifact[Policy],
) -> Linked[Artifact[Answer]]:
    ...
```

The runtime validates the result against the return annotation, commits it as a
typed artifact, and wakes downstream ports. `flow.validate()` checks that every
required output/input is reachable before anything runs, and mypy sees the same
models.

That is the practical difference from stringly-typed agent state: there are no
`state["some_key"]` lookups and no hidden runtime-only shape. Wiring is explicit
too: `.changed` / `.where(...)` / `.debounce()` on ports, `node.case(Model)` for
union results, `flow.join(..., key=...)` for correlated all-of wakeups.

## Injection, not globals

Nodes and tools receive collaborators by type: the configured provider, a
catalog, a client. Register them once on `RuntimeResources`; tests replace them
without monkeypatching:

```python
# not-run: illustrative — Catalog is your app type
from reactifact import RuntimeResources


@tool
async def price(item: str, catalog: Catalog) -> str:
    return str(catalog.price(item))


resources = RuntimeResources.from_env()
resources.register(Catalog, Catalog("prices.csv"))
app = flow.compile(config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())
```

`Injected[T]` marks an ambiguous collaborator; `ResourceKey` in
`Annotated[T, KEY]` handles duplicate instances, lists, callables or scalars. A
missing required service fails with `MissingResourceError`; `T | None` is an
explicit optional dependency.

## No `Command`

Path decisions are data:

- a node wakes on its ports; branch a union result with `node.case(Model)`;
- `flow.any_of(...)` / `flow.join(...)` express alternatives and barriers;
- `add_router(...)` adds a classifier with deterministic fallback;
- a human pause is a `PendingQuestion` artifact — `Human[T]` inside a node for
  a typed answer via `ctx.resume(question_id, value)`, or `PendingQuestion` +
  `add_approval_interpreter` for free-text chat with `resume_pending=True`;
- a loop is an artifact cycle bounded by `Budget` and declared with
  `allow_cycles` when expected.

There is no imperative “go to node X” instruction to keep in sync with state.

## No single `TypedDict` state

reactifact keeps a `Context` of **typed artifacts** instead of one shared state
object:

| LangGraph-shaped state | reactifact |
| --- | --- |
| one shared object, often `TypedDict` | many typed artifacts, each with id/version |
| a node reads/mutates keys | a node declares typed inputs (`Artifact[T]`, `list[Artifact[T]]`) |
| shape checked by convention/tests | Pydantic validation at commit + Flow validation |
| “who changed this?” via logs | provenance relations built into commits |
| every node sees the whole state | each node sees typed ports/resources it declares |
| parallel writes need reducers | multiple producers of one type are normal; one atomic patch per node |

If your domain really is one document, model it as one artifact — the runtime
does not force every node to carry the whole world. Branch/merge and replay work
on artifacts rather than on an opaque dictionary.

## Returned changes, not mutation

A node does not mutate shared state in place. It returns a typed result:
`Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, `Outbox`, or a model. The
runtime compiles the whole set into one atomic patch — all of it lands, or none
does.

```python
# not-run: illustrative
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Question, evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.text), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

Because the patch is committed with reads/writes/relations, replay and
provenance do not depend on a separate logging layer. Low-level `Effects` remains
available inside a node for batched/conditional writes.

## One model, any size

| Need | Same building blocks |
| --- | --- |
| a script or job | `Flow` + `flow.run()` or `flow.compile(...).run()` |
| an HTTP service | the same app + `app.http()` / `app.router()` |
| a conversation | the same app + `app.chat(store=...)` |
| several outputs / branches | `node.case(Model)`, `flow.any_of`, `flow.join` |
| a known pattern | `reactifact.recipes` builder (`llm_step`, `add_router`, `add_plan_execute`, …) |
| RAG / tools | `@tool`, `add_search_sources` / `add_materialize_doc`, `create_tool_agent` |
| human approval | `Human[T]` / approval recipes |
| long-lived sessions | `SessionStore` + replay |
| evaluation / operations | `ScenarioLab`, traces, metrics, online eval |

There is no “simple mode” that later has to be replaced by an “advanced mode”. A
one-node Flow is still a Flow; adding a branch, a tool loop or a session does not
change the model.

## Everything in one place

| Layer | What is in the box |
| --- | --- |
| **Flow & recipes** | `Flow`, typed ports/nodes, `node.case`, `flow.join`, recipe builders |
| **Tools & interop** | `@tool`, `create_tool_agent`, `ToolLoop` (typed events), `ObservationStore`, `ToolPolicy`, MCP client/server, A2A |
| **Sessions & chat** | `SessionStore`, `Chat`, streaming/history, HITL turns |
| **Traces & metrics** | `Tracer`/`TraceStore`, spans, LLM/tool calls, dashboards, OTLP/Langfuse, metrics |
| **Evaluation** | `ScenarioLab`, `Dataset` + deterministic metrics + LLM judges, online eval, `reactifact check` |
| **Knowledge** | optional `reactifact.knowledge`: connectors → chunks → hybrid retrieval → indexes, `IndexSource` |
| **Durability & replay** | commits, checkpoints, `SessionStore`, `replay`, `branch`/`merge`, deterministic `context_hash` |
| **Safety & control** | budgets, retries, guardrails, authz, quotas, `ToolPolicy`, HITL |
| **Transports** | CLI, FastAPI, daemon, MCP, A2A; `app.http()`, `app.chat()` |

Optional pieces (FastAPI, Postgres, Qdrant, MCP, A2A) are extras imported lazily,
so the core stays dependency-light. Turning a Flow into a chat app or scheduled
job is a method call, not a rewrite.

## What you get

| Property | In practice |
| --- | --- |
| **Typed state** | `Claim`, `Evidence`, `Answer`, `Calculation` — schemas, not strings |
| **Provenance** | every derived artifact links to inputs; answers are auditable without the prompt |
| **Versioned history** | every run is a commit: `diff`, `at`/`checkout`, `branch`, three-way `merge`, deterministic replay |
| **Reactive scheduling** | the next node follows from typed ports/artifacts that exist |
| **Determinism where it matters** | calculations stay in Python; the LLM reasons and writes |
| **Production controls** | budgets, retries, guardrails, authorization, approval, quotas |
| **Observability** | traces, spans, tool calls, token/cost stats, metrics, online evaluation |
| **Testability** | `ScenarioLab`, `FakeLLM`, record/replay, `test_client()` |
| **Thin app layer** | `Flow`, `Application`, `Chat`, `@tool`; no framework app |
| **No lock-in** | dependency-light core; FastAPI/Postgres/MCP/vector stores are optional extras |

## The graph still exists — you just do not draw it

There is always a dependency graph underneath: typed ports and artifacts are
edges, and the runtime walks it. The difference is **authorship**. You declare
typed ports and nodes; the graph cannot drift from code.

## When reactifact is not the answer

- **A truly fixed script.** If the sequence never depends on data, plain Python
  is simpler.
- **A managed platform today.** reactifact is a library: no hosted execution, no
  admin UI, no enterprise support contract.
- **A large pre-built ecosystem.** LangGraph and CrewAI have more integrations;
  reactifact is deliberately small and code-first.
- **No interest in determinism, provenance or audit.** If “the model figured it
  out” is enough, this ceremony is not buying anything.

Everything else — assistants that gather evidence, verify claims, calculate,
respect budgets, ask humans and can be audited later — is the case reactifact is
built for.
