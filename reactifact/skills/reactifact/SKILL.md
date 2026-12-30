---
name: reactifact
description: Build, extend, refactor, review, inspect or debug Python agents with reactifact, the typed-port Flow runtime for artifact-driven agents. Use this whenever the user mentions reactifact, artifacts, a Context, Flow, ports, nodes, recipes, Effects, provenance, wiring/contracts or a reactive agent graph, or asks for an agent pipeline, recipe or multi-agent flow in Python — even when they do not name the framework. This is the entry point of the reactifact skill pack; it holds the mental model and routes to the focused skills (agents, llm, rag, knowledge, testing, eval, observability, migration). Do not use it for generic Python questions that involve no agent pipeline.
---

# reactifact — the mental model and the working loop

> **This skill pack is the canonical API surface.** Read it before opening
> `reactifact` source or inventing helpers. The installed bundle matches the
> version reported by `pip show reactifact`; if a symbol is missing, say so or
> check `reactifact.__version__` — do not guess a legacy API.

reactifact is a reactive runtime over **typed, versioned, provenance-aware
artifacts**. There is no imperative orchestration and no mutable state dict.
The graph of artifacts *is* the program state.

The single authoring object is **`Flow`**: you declare typed `flow.input(Model)`
ports, mount typed callables with `flow.node(...)`, select result variants with
`node.case(Model)`, and expose terminals with `flow.output(...)`. Reusable
patterns are builder functions such as `llm_step`, `create_tool_agent`,
`map_reduce`, `add_window_pruner`, `add_materialize_doc`, etc.

Need this skill first, then load only the focused skill the task needs (see the
routing table below). Loading every skill wastes context and blurs the rules.

**When not to use it.** A fixed A → B → C chain, a one-off script, or a single
function call does not need a runtime: plain Python (or LangGraph) is simpler.
reactifact earns its keep when state is shared across nodes, must be auditable,
or must be re-derived after a crash. Don't wrap every script in a `Flow`.

## The three invariants

Everything else follows from these. Violating one is what makes an LLM's
reactifact code look like LangChain wearing a costume.

1. **State changes only through returned results.** A node returns a Pydantic
   model, `Artifact[T]`, `Linked[T]`, `Updated[T]`, `Deleted[T]`, `Human[T]`,
   `Outbox[T]`, or a list/tuple of them. Never assign to the context or mutate
   `artifact.data`. The runtime commits the change set as one atomic patch.
2. **Ports declare wiring and lifecycle; node parameters are typed reads.**
   `flow.node(fn, inputs={...})` connects typed ports. For a plain linear
   A -> B -> C sequence, `flow.chain(source, fn1, fn2, ...)` mounts the steps
   and auto-binds each step's single compatible unbound parameter to the
   previous output (pre-mount a `flow.node(...)` handle to attach extra inputs
   or options); `flow.fanout(source, fn1, fn2, ...)` does the same for several
   independent branches and returns ordered handles; ambiguous matches raise
   `TypeError`. A port is a wake
   contract: `.created` / `.updated` / `.changed` / `.deleted`, `.where(pred)`,
   `.debounce()`, `.readonly()`, `.subclasses()`. `flow.join(a, b, key=...)`
   wakes only when every joined type exists for a key; `flow.any_of(...)` wakes
   on any alternative. The node's return annotation declares exactly what it
   may produce/delete.
3. **Everything is a typed artifact with provenance.** Answers link to their
   evidence (`Linked(Artifact(...), links=((SUPPORTED_BY, evidence),))`);
   downstream code and `reactifact.eval` trust the graph, not the prose.

## Pick the primitive, not the workaround

Start at the top; only move down when the higher-level form genuinely cannot
express the task.

1. **`Flow` + typed nodes.** `flow.input(Model)` creates an input port;
   `flow.node(fn, inputs={"question": q}, name="answer")` mounts a plain sync or
   async callable. Annotate parameters with artifact models, `Artifact[T]`,
   `list[Artifact[T]]`, `T | None`, or `Context` when the body genuinely needs
   a context query/announcement. Return a model/`Artifact`/`Linked`/etc.
2. **Ports for event-shaped work.** Use `.changed`, `.where(...)`,
   `.debounce()`, `.readonly()`, `node.case(Model)` for union results,
   `flow.any_of(...)` for alternative fan-in, and `flow.join(...)` for
   correlated all-of wakeups. Use `flow.output(port)` for terminal ports.
3. **A recipe builder** when the flow is a known pattern:
   `llm_step`, `create_tool_agent`, `add_router` / `add_approval_gate`,
   `add_approval_interpreter` / `add_approval_clarifier`,
   `add_plan_execute`, `add_reflection_loop`, `add_status_transition`,
   `add_cleanup_plan` / `add_*_cleanup`, `add_seed_request` /
   `add_seed_identity`, `add_turn_context`, `add_search_sources` /
   `add_materialize_doc`, `add_window_summarizer` / `add_window_pruner` /
   `add_rolling_digest_summarizer`, `map_reduce`, `swarm`.
4. **Low-level API only when the flow is genuinely imperative:** inside a node
   callable you may take `context: Context` for a direct query, progress
   announce, or a custom `Artifact` with an explicit id/update. This is an
   escape hatch, not the authoring style; document why in a comment.

The same ladder applies to conversations: prefer `add_turn_context` +
`TurnContext` over every node taking `Context` and rebuilding the transcript.

## Tools and typed services

An external operation is a `@tool` (or a `Tool`/`FunctionTool` when you need
full control); an LLM picks it inside `create_tool_agent` / the tool loops. A
tool's plain-class parameter is **injected** from `RuntimeResources`, not sent
to the model:

```python
# not-run: illustrative — K8sClient is your app type
from reactifact import RuntimeResources, tool


@tool
async def get_pod(name: str, k8s: K8sClient) -> dict:
    """Need one pod by name."""
    return await k8s.get(name)


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

Use `Injected[T]` (shorthand for `Annotated[T, Inject()]`) only when the type
would otherwise be read as data — a pydantic/dataclass collaborator, or a
`NewType` resource key. Full details: `references/injection.md`; tool loops and
HITL: `reactifact-llm/references/tools.md`.

## Canonical example

The smallest end-to-end flow: an input `Question`, one typed node producing
`Answer`, a terminal output, and a run to fixpoint.

```python
from pydantic import BaseModel
from reactifact import Context, Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)

ctx = Context()
ctx.create(Question(text="hello"))
flow.compile(validate=False).run_context(ctx)
assert ctx.latest(Answer).data.text == "HELLO"
```

`flow.run(seed, resources=...)` runs a fresh context; `flow.compile(config=...)`
returns an `Application` with `.run_context(ctx)` / `.arun_context(ctx)` and
`.runtime(ctx)`. `RunConfig` owns resources, budget, tracing and concurrency;
`Application` adds chat, HTTP, daemon, MCP/tool and test transports. See
`references/application.md` before writing a full app.

## Choose the entry point

| Need | Use | Why |
| --- | --- | --- |
| one run of a flow (script, job, service) | `flow.compile(config=RunConfig(...))` or `flow.run(seed)` | `Flow` owns structure; `RunConfig` owns resources/budget/tracing |
| a persisted multi-turn chat | `flow.compile(...).chat(...)` | sessions, `invoke/stream/history/answer`, test client, shared config |
| union branch | `route = flow.node(fn, ...)`, then `route.case(ModelA)` / `.case(ModelB)` | each case is a typed port |
| linear typed chain | `flow.chain(q, f1, f2, ...)` or `stage.chain(...)` | auto-binds previous output to each step's compatible unbound input; returns last node |
| parallel branches from one source | `flow.fanout(q, f1, f2, ...)` or `stage.fanout(...)` | auto-binds one source to each branch; returns ordered handles |
| several alternatives / all-of barrier | `flow.any_of(a, b)`, `flow.join(a, b, key=...)` | explicit fan-in semantics |
| custom `Context`/`Session`/scheduler | `app.runtime(ctx, session=..., scheduler=...)` | full control without importing internal classes |
| inspect/gate the contract | `flow.wiring()`, `flow.describe()`, `flow.mermaid()`, `flow.validate()` | declared graph, no run, no LLM |

For branching, return a union from one node and bind each case port:

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Flow


class Request(BaseModel):
    text: str


class Billing(BaseModel):
    order_id: str


class Support(BaseModel):
    topic: str


class Reply(BaseModel):
    text: str


def route(request: Request) -> Billing | Support:
    if "invoice" in request.text:
        return Billing(order_id="inv-1")
    return Support(topic="general")


flow = Flow("router")
request = flow.input(Request)
routed = flow.node(route, inputs={"request": request}, name="route")
billing = flow.node(
    lambda bill: Reply(text=f"billing {bill.order_id}"),
    inputs={"bill": routed.case(Billing)},
    name="billing",
)
support = flow.node(
    lambda case: Reply(text=f"support {case.topic}"),
    inputs={"case": routed.case(Support)},
    name="support",
)
flow.output(billing).output(support)
```

## Inspect and gate a flow

```python
from pydantic import BaseModel
from reactifact import Flow


class Note(BaseModel):
    text: str


class Summary(BaseModel):
    text: str


def summarize(note: Note) -> Summary:
    return Summary(text=note.text)


flow = Flow("qa")
note = flow.input(Note)
out = flow.node(summarize, inputs={"note": note}, name="summarize")
flow.output(out)

report = flow.wiring()          # validate=True by default
print(report.to_text())
print(flow.describe().to_dict())
```

- CLI gates: `validate --strict`/`--max-warnings N`/`--format json`,
  `contracts --snapshot PATH`, `contracts --diff PATH --fail-on-drift`,
  `trace ... --wiring MODULE`, `quarantine ... --fail-on-open`.
- A CLI source can be a `Flow`, an `Application`/compiled Flow, a list of
  runtime units, or a zero-argument factory (`module:build_flow`).
- Expectations/waivers/stage acks and quarantine are inspected by the same
  surfaces: `flow.validate()` reports `unwaived`/`waiver_expired` and
  `expectation_stage_promoted`, `flow.describe()` lists expectation stages,
  canonical `artifact_type_id`, waivers and acks; runtime quarantine markers go
  to the `/hitl` Quarantine queue tab/API and `reactifact quarantine` CLI; see
  `reactifact-agents` and `docs/en/patterns.md`.

## The working loop

Follow this order for any non-trivial task. Each step has an exit criterion —
do not skip ahead, because a wrong artifact model is expensive to unwind.

1. **Design the artifacts.** Name the `BaseModel` types and the provenance
   edges between them. Exit when every piece of state the user mentioned is a
   type, and every "because/which supports" is a relation.
2. **Design the ports and nodes.** For each transformation: which input port
   wakes it, what it reads, what it returns. Exit when inputs and outputs are
   typed artifacts and wake/fan-in semantics are explicit.
3. **Implement the node bodies.** Deterministic logic in Python, the LLM only
   for reasoning. Return a model/`Linked`/`Human`/etc.; never mutate state.
   Exit when every terminal answer links its evidence. → `reactifact-agents`,
   `reactifact-llm`
4. **Wire and run.** Build the `Flow`, mount recipes where they fit, call
   `flow.run(seed)` or `flow.compile(...).run_context(ctx)`. Exit when the run
   reaches a fixpoint and produces the target artifact.
5. **Test, then evaluate.** Assert on the produced graph with `ScenarioLab`
   (deterministic, no network), then measure quality over a dataset.
   → `reactifact-testing`, `reactifact-eval`.

For an existing codebase, do steps 1–2 as a review first: find the places that
mutate state or call nodes directly, and turn those into the model above —
`reactifact-from-langchain` and `reactifact-from-crewai` have the mappings.

## Routing table

| Task | Skill | Key reference |
| --- | --- | --- |
| Write/review nodes, ports, joins, provenance | `reactifact-agents` | `reactifact-agents/references/consume.md`, `reactifact-agents/references/effects.md` |
| Add an LLM node, structured output, tools, budget | `reactifact-llm` | `reactifact-llm/references/providers.md`, `reactifact-llm/references/tools.md` |
| Assemble an app, transports, lifecycle | this skill | `reactifact/references/application.md` |
| Branching, joins, validation, contracts | this skill | `reactifact/references/pipeline-wiring.md` |
| Pre-commit expectations, waivers, quarantine, aggregate checks | `reactifact-agents` | `docs/en/patterns.md` |
| Stable artifact ids and idempotency | `reactifact-agents` | `reactifact-agents/references/ids-and-keys.md` |
| Project layout and scaffolding | this skill | `reactifact/references/project-layout.md` |
| Register/inject app services into nodes or tools | this skill | `reactifact/references/injection.md` |
| Upgrade an existing reactifact app | this skill | `reactifact/references/migration.md` |
| Retrieve from files/CSV/web/knowledge, RAG, fan-out | `reactifact-rag` | `reactifact-rag/references/sources.md` |
| Build/refresh a knowledge corpus, connectors, indexes, jobs, `/knowledge` | `reactifact-knowledge` | `docs/en/knowledge.md`, `examples/knowledge_formats` |
| Guardrails, prompt masking, authorization/scopes, per-tenant quota | this skill | `reactifact/references/trust-and-safety.md` |
| Test/debug a flow deterministically | `reactifact-testing` | — |
| Score quality over a dataset, CI gate | `reactifact-eval` | — |
| Traces, metrics, sessions, durability, CLI/viz, trace overlay | `reactifact-observability` | — |
| Call or serve another agent over A2A (Agent2Group) | `reactifact.a2a` (module, not a skill) | `docs/en/a2a.md` |
| Port LangChain/LangGraph code | `reactifact-from-langchain` | — |
| Port CrewAI crews/flows | `reactifact-from-crewai` | — |

The `docs/en/...` paths point into the reactifact repository (or the docs site
https://bzdvdn.github.io/reactifact/): an installed skill bundle carries only
the skills and their `references/`, not the docs tree.

Docs (when the skills are not enough): `docs/en/concepts.md`,
`docs/en/effects.md`, `docs/en/recipes.md`, `docs/en/providers.md`,
`docs/en/testing.md`, `docs/en/eval.md`, `docs/en/observability.md`.

## Top mistakes (and the structural fix)

| Wrong | Right |
| --- | --- |
| `context.state["x"] = v`, or mutating `artifact.data` | return a model/`Artifact`/`Linked`/`Updated` |
| treating a node's return value as a function result | return the model/`Artifact` — the runtime commits it as an artifact; downstream ports read it |
| calling another node directly | connect ports via `flow.node(..., inputs=...)`; the runtime schedules |
| a fresh `Runtime` per request with an empty context | seed the context; keep one session across turns |
| state in a module global or a plain dict | make it an artifact (typed, versioned, traced) |
| free-text answer with no links | return `Linked(..., links=((SUPPORTED_BY, evidence),))` |
| a manual `isinstance(trigger...)` guard | split with `node.case(Model)` or `.where(predicate)` on the port |
| wiring behavior inside a node body | put wiring in `flow.node` inputs / recipes |
| guessing an API from memory | check it: `python -c "import reactifact; help(...)"` or the docs |

## Glossary

- **Artifact** — an immutable, typed snapshot in the `Context`
  (`ctx.latest(T) -> Artifact[T]`; `.data` is your pydantic model, `.id`,
  `.version`, `.content_hash`). History lives in the context store.
- **Context** — the queryable artifact graph (`latest`, `list_artifacts`,
  `related`, `relations`, `get`, `artifact_version`).
- **Flow** — the typed-port graph authoring object: `input`, `node`, `join`,
  `any_of`, `output`, `compile`, `run`/`arun`, `groups`, `validate`, `wiring`,
  `describe`, `mermaid`, `artifacts`.
- **Port** — a typed edge with lifecycle (`created`/`updated`/`changed`/
  `deleted`), filters (`.where`), debounce, read-only and subclass matching.
  `node.case(Model)` selects one variant of a union result.
- **Application** — the runnable app from `flow.compile(...)`; owns
  `run/arun/astream`, `chat`, HTTP, daemon, MCP/tool and test transports.
- **RunConfig** — runtime settings and `resources` (a `RuntimeResources` or a
  `ResourceContext` factory).
- **RuntimeResources** — typed app dependencies: providers, clients, authz,
  memory, sources. Register with `resources.register(Type, instance)`.
- **Injected** — `Injected[T]` is the shorthand for `Annotated[T, Inject()]`;
  mark a pydantic/dataclass collaborator or a `NewType` key so it is injected
  instead of read as data. Plain classes/protocols need no marker.
- **ArtifactKey** — a named stable id scheme (`answer:<query_id>`) shared by
  keys, writes, idempotent reads and cleanup.
- **NewType** / **ResourceKey** — a type-level key (`NewType`) for duplicate
  concrete instances/containers, or a `ResourceKey` in `Annotated[T, KEY]` for
  protocols, callables and dynamic keys.
- **Tool** — an external operation with a JSON schema; `@tool`, `FunctionTool`
  or a `Tool` subclass.
- **Node** — a typed callable mounted on a Flow: artifact parameters in, one
  typed result (model/`Artifact`/`Linked`/`Updated`/`Deleted`/`Human`/`Outbox`)
  out.
- **Recipe** — a builder function that mounts a reusable fragment on a Flow
  and returns typed port(s)/handle(s), e.g. `llm_step`, `create_tool_agent`,
  `add_router`, `add_materialize_doc`, `map_reduce`.
- **Join** — `flow.join(a, b, key=...)` wakes once when every joined type
  exists for a key; bound parameters resolve from the correlated group.
- **Deleted / Updated / Human / Outbox / Linked** — typed node result
  primitives for deletions, optimistic updates, HITL questions, outbox intents
  and explicit provenance links.
- **Effects** — the low-level produce-scoped escape hatch; compiled into one
  `Patch` inside legacy/runtime integrations.
- **Progress** — an ephemeral UI status (`ProgressEvent`, never committed);
  `kind` is a `ProgressKind` (`status`, `agent`, `tool`); tool loops announce
  `tool` with `phase`/`tool`/`ok`/`latency_ms`, and `Chat` forwards
  `status`+`tool` as distinct frames.
- **CurrentRequest** — read-only `Mapping` of `Runtime.arun(request=...)`.
- **TurnContext** — a recipe artifact with the current query, previous query,
  window and digest, so downstream nodes need no `Context`.
- **Relation** — a typed provenance edge (source —relation→ target): core
  `RelationName` constants or registered `RelationSpec`s via
  `register_relation(...)`; stored as its name string.

## Self-check before you are done

1. No node assigns to `context` or to `.data` — return a model/`Artifact`/
   `Linked`/`Updated`/etc. instead.
2. Every terminal artifact (answer/report/decision) has a provenance edge to
   what justifies it.
3. Every node's inputs and outputs are typed ports/artifacts, and `flow.output`
   names the terminals.
4. Tests assert on artifacts, the path, and relations — not on returned values
   — and pass with no network (`FakeLLM`/`ReplayLLM` or no LLM at all).
5. You verified the real API of anything you were unsure about; you did not
   invent a signature.

## Where to look

- `references/effects-and-state.md` — reading state, ids, provenance,
  multi-turn sessions, determinism.
- `references/application.md` — application assembly, transports, lifecycle,
  ownership, HITL and invocation identity.
- `references/pipeline-wiring.md` — contract, Flow wiring, branching, joins,
  stages, validation.
- `references/project-layout.md` — generated app/daemon layout and CLI checks.
- `references/injection.md` — typed resources, `Injected`/`NewType`/`ResourceKey`,
  overrides and ownership.
- `references/migration.md` — current upgrade checklist and canonical
  Flow replacements; older guides live in `docs/en/migrating.md`.
- The focused skills above, and the bundled examples in `examples/`
  (`knowledge`, `knowledge_formats`, `repair`, `devops`, `forklab`,
  `fintech_audit`, `chat`).
