# Constitution of the Reactifact Runtime

> **Status:** Current architecture and contribution rules (reviewed 2026-12-18,
> 0.41 development line).
>
> **Scope:** This is the stable mental model for authors and contributors. For
> signatures use the generated [reference](reference/index.md) and [API
> map](en/api.md); for narrative guides start at [Concepts](en/concepts.md).
> The old 0.25-era design essay is preserved in git history and is **not** the
> current API contract.

---

## 0. Executive Summary

Reactifact is a Python runtime for **typed, reactive agent graphs**.

A `Flow` is a graph. Its vertices are typed Python nodes; its edges are typed
artifact ports with lifecycle semantics; optional `Flow.stage(...)` blocks group
nodes into ordered execution phases. Unlike an imperative orchestration graph,
the graph is made of typed artifacts rather than a mutable shared state dict,
and the runtime derives which node can run from artifact state changes rather
than from hand-maintained `goto` instructions.

The fundamental execution loop is:

```text
                      ┌──────────────────────────┐
                      │ Context                  │
                      │  typed artifacts         │
                      │  versions + commits      │
                      │  provenance + events     │
                      └────────────┬─────────────┘
                                   │ changed / produced
                                   ▼
                      ┌──────────────────────────┐
                      │ Flow graph dispatch      │
                      │  typed ports / stages    │
                      │  node / recipe matching  │
                      └────────────┬─────────────┘
                                   │ node returns typed result
                                   ▼
                      ┌──────────────────────────┐
                      │ effects slot → Patch     │
                      │  atomic commit           │
                      └────────────┬─────────────┘
                                   │
                                   ▼
                      Context v+1 + events + provenance
```

Everything else — tools, MCP/A2A, retrieval, knowledge ingestion, HITL,
outbox, budgets, branching, sessions, traces, scenarios, evals and replay — is
built around these primitives.

### Core primitives

```text
Context, Artifact, Flow, FlowStage, NodeHandle, Port, Stage,
Effects, Patch, Application, RuntimeResources, Source, Tool,
Tracer, TraceStore, ScenarioLab
```

---

## 1. Thesis

### 1.1 Problems with imperative orchestration

State-machine frameworks make the orchestration graph explicit: nodes plus
edges plus a shared state object. That is a good contract for a fixed workflow.
For knowledge work, the useful path is often not known until the request
arrives — one question needs a spreadsheet and a policy; the next needs a web
page, a ticket and verification; a third needs a human approval.

Reactifact keeps the graph, but changes what edges and state are:

- **Nodes** are typed Python callables, sync or async.
- **Edges** are typed artifact ports with lifecycle selectors and joins.
- **State** is a versioned `Context` of immutable typed artifacts, not a
  mutable `TypedDict`.
- **Stages** group nodes into ordered phases with quiescence barriers when
  ordering matters.
- **Scheduling** is reactive: the runtime wakes nodes when artifacts/events
  exist, bounded by budgets and deterministic commit order.
- **Provenance, contracts, traces, scenarios, evals and replay** are part of
  the runtime, not an optional second stack.

### 1.2 What "derived" vs "explicit" means

The graph is explicit in code (`flow.input`, `flow.node`, `flow.stage`,
`flow.output`) and statically inspectable (`flow.validate()`,
`flow.describe()`, `flow.wiring()`). What is *derived* is the per-run execution
trace: which nodes actually run, in which order, and with which artifact
instances — because that depends on the current `Context` and request.

There is no separate imperative `Command(goto=...)` layer to keep synchronized
with typed artifacts.

---

## 2. Context and Artifacts

### 2.1 Context is versioned state

`Context` stores typed artifacts, commits, history, provenance relations and
pending events. It is the single source of truth during a run. Resources
(providers, sources, clients, authz, metrics, budget config) live on
`RuntimeResources`, not in artifacts.

### 2.2 Artifacts are typed, immutable handles

An `Artifact[T]` is a handle to a Pydantic model payload at a specific id,
version and content hash. Updating an artifact creates a new version. This
makes diff, replay, branch/merge, provenance and audit structural operations
rather than log reconstruction.

Artifacts are domain data, not chat messages: `Question`, `Evidence`, `Order`,
`Decision`, `Reply`, `PendingQuestion`, `PendingAction`, `Deletion`, etc.

### 2.3 Patches are atomic

A node does not mutate context in place. It returns typed results (or writes to
the scoped `Effects` slot) and the runtime compiles the whole change set into
one `Patch`. All operations in a patch commit together or none do. Commits carry
author, reads, writes, operations and parent links.

### 2.4 Provenance is first-class

Every derived artifact can link to its inputs (`derived_from`, `supported_by`,
`calculated_from`, `extracted_from`, custom relations). Provenance is queryable
(`context.related`, `context.sources`) and visible in contracts, traces and
visualization. The runtime records read/write provenance automatically from
bound ports; nodes can add explicit `Linked(...)` edges or effects links.

---

## 3. The Flow Graph

### 3.1 `Flow` is the authoring surface

`Flow` owns typed inputs, nodes, ports, stages and outputs. It compiles to a
cached `CompiledFlow` snapshot; mutations invalidate the snapshot. `Application`
wraps a snapshot with `RunConfig`, resources, tracing, sessions and transports.

A minimal flow:

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=f"you asked: {question.text}")


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
app = flow.compile()
```

`flow.groups` and `flow.pipeline.groups` expose the cached native scheduling
units; `flow.pipeline` is the compiled definition snapshot. `Application`
never rebuilds the graph behind your back.

### 3.2 Nodes and typed ports

- Node callables declare typed parameters and return annotations. No bare
  `Any`; pydantic models are artifacts, plain classes/`Injected[T]` are
  injected resources, `Context`/`CurrentRequest`/`Progress` are built-ins.
- `inputs={...}` binds a source port/handle to a parameter; `flow.connect` and
  `node.in_(Model, param=...)` fill a binding.
- Ports select lifecycle events: `.created` (default), `.updated`, `.changed`,
  `.deleted`, plus `.where(pred)`, `.debounce()`, `.readonly()`,
  `.subclasses()`.
- `flow.any_of(...)` fans in alternatives; `flow.join(..., key=...)` is a
  correlated all-of barrier; `node.case(Model)` selects a union branch.
- Optional typed parameters (`T | None`) and collections are read contracts;
  required scalar inputs gate execution unless explicitly read-only.
- `Annotated[T, Unscoped()]` reads matching artifacts across correlation scopes.

### 3.3 Stages group nodes and order execution

`with flow.stage(name, wake=..., reopen=...) as s:` returns an explicit
`FlowStage` builder. Nodes are registered through `s.node(...)`; recipes accept
`Flow | FlowStage`, so they can be mounted flat or inside a stage.

Stages compile to native `Stage` / `StagedSchedule` objects: each stage runs to
quiescence before the next, with optional re-entry (`reopen=True`) and wake
modes (`turn`, `context`, `events`). Flat and staged flows cannot be mixed.
Stages are both execution barriers and logical grouping in contracts/traces;
they do **not** merge multiple nodes into one scheduling unit. One Flow node is
one scheduling unit and one span.

### 3.4 Validation and contracts

Static validation runs before a run (`flow.validate()` / `Application`
construction). It catches unknown inputs, dead outputs, unreachable nodes/steps,
step gates outside a group's wake set, lifecycle-aware cycles/self-wakes (for
example `created → Updated[T]` is not a cycle) and stage order errors. `Deletion`
is a built-in internal terminal.

`flow.describe()` / `flow.wiring()` / `flow.mermaid()` derive contracts,
wiring tables and diagrams from the same compiled graph the runtime executes.
The web contracts page renders those definitions and is dark-first by default.

---

## 4. Execution Semantics

### 4.1 Reactive loop

`Runtime.arun` runs generations until quiescence, budget exhaustion, iteration
limit, stop or error. A generation:

1. takes pending events that match a scheduling unit;
2. runs matching nodes (bounded by concurrency limits);
3. compiles successful effects into patches and applies them atomically;
4. emits created/updated/deleted events and drains outbox actions;
5. saves session state at the configured boundary;
6. repeats while pending work remains.

No-op node executions are not committed, avoiding trace noise. Failed nodes
either propagate (default fail-loud) or are isolated when `isolate_errors=True`.

### 4.2 Determinism and replay

Given the same seed/state, deterministic nodes and a deterministic provider
(fake/replayed), the runtime produces the same commit sequence and
`context_hash`. `ReplayLLM`, tool record/replay, `reactifact replay --verify`
and persisted sessions make runs verifiable. Model output is never trusted as a
calculation; deterministic work belongs in Python nodes/tools.

### 4.3 Stateful subsystems

- **HITL**: `Human[T]` returns a `PendingQuestion` artifact; answering it via
  `Context.resume` or the next `Chat` turn emits a typed answer artifact.
- **Outbox**: `Outbox[T]` records a `PendingAction`; the configured dispatcher
  performs external I/O after commit, once per idempotency key and with
  persisted failure state.
- **Sessions/memory**: `SessionStore` persists contexts and pending events;
  `Chat` manages turns, history, memory recipes and resumable approvals.
- **Branching/merge**: `Context.branch`/`merge` support parallel explorations
  with explicit conflicts and policy resolution.

---

## 5. Single-Process Boundary

Reactifact is a **library with a single-process runtime**, not a distributed
queue or managed platform. One `Application` drives one local runtime.

- Durable state is an explicit store/session/backend choice.
- Horizontal scaling is the deployer’s queue/scheduler around the app, not a
  hidden cluster mode.
- There are no exactly-once distributed-delivery promises; idempotent artifact
  ids and outbox actions provide safe retries inside the documented model.
- FastAPI, Postgres, MCP, A2A and vector stores are optional adapters/extras,
  lazily imported so the core stays dependency-light.

---

## 6. Observability, Testing, Eval, Knowledge

### 6.1 Tracing

`Tracer` records runs as `RunTrace`/`AgentSpan`: trigger event, declared
contract, `reads`/`writes`, `steps` (`StepRun` with latency and
operations), tools, LLM calls, knowledge operations, lifecycle stage and errors.
The dashboard (`/traces`) shows stage grouping, output artifact chips, steps,
waterfall and causal chain; SQLite/Postgres stores persist it, with optional
Langfuse/OTLP exporters. Observability is best-effort and must never break the
business run.

### 6.2 Contracts and scenarios

Contracts are static; scenarios are behavioral. `ScenarioLab(Application)`
seeds artifacts, runs the app, injects tool/resource faults/stubs, captures
tools/traces/events and asserts on artifacts, relations, path, tools, LLM usage,
operations, errors and golden snapshots. `request=` is forwarded into
`Runtime.arun` symmetrically with `Application`/`Chat`.

### 6.3 Evaluation and knowledge

`reactifact.eval` provides deterministic metrics, datasets, retrieval metrics
and optional LLM judges; `reactifact.knowledge` is an optional code-first
ingestion/retrieval layer (connectors → chunks → indexes → `IndexSource`).
Neither is required to use `Flow`/`Application`.

---

## 7. Design Rules

1. **State is typed artifacts, not strings/dicts.**
2. **A Flow is a typed graph; dispatch derives from artifact state, not a
   separate imperative router.**
3. **Nodes return typed changes; `Effects` is the low-level escape hatch.**
4. **One atomic patch per node execution; no in-place mutation.**
5. **Every derived artifact can explain its provenance.**
6. **Determinism where it matters: calculations in Python, model for reasoning
   and prose; context hash + replay verify the run.**
7. **Static contracts fail before a run; scenarios fail before production.**
8. **HITL, outbox, budget and retry are runtime primitives, not ad-hoc code.**
9. **Injected collaborators are typed resources; optional dependencies are
   explicit (`T | None`), missing required resources fail loudly.**
10. **Recipes compose typed builders; they never hide graph structure or bypass
    validation.**
11. **Adapters (CLI/HTTP/daemon/MCP/A2A) are thin over the same `Flow`/
    `Application`; they are not a second runtime.**
12. **Observability is best-effort; tracing failures never alter business
    outcomes.**
13. **Keep the core dependency-light; optional features stay lazy imports.**
14. **Stages are explicit when order matters; flat dispatch is the default
    when reactive composition is enough.**
15. **Breaking changes before 1.0 require a migration guide, ADR when
    architectural, and updated docs/skills/reference.**

---

## 8. API Stability Tiers (pre-1.0 freeze plan)

- **Core:** `Context`, `Artifact`, `Flow`, `FlowStage`, `Stage`, `NodeHandle`,
  `Port`, `Effects`, `Patch`, `Application`, provenance, HITL/outbox,
  `RuntimeResources`, `Source`, `Tool`, `Injected`/`Unscoped`, `RunConfig`,
  `Budget`.
- **In the box:** testing (`ScenarioLab`/golden/plugins), tracing stores &
  dashboard, providers, knowledge, eval, masking, guardrails/authz/quota, MCP,
  A2A, web/chat adapters.
- **Recipes:** `reactifact.recipes` builders. Additive after 1.0; keep names
  and options stable.

Pre-1.0 API changes must be documented in `CHANGELOG.md`, a migration guide and
if architectural an ADR under [decisions](decisions/README.md). The generated
[reference](reference/index.md) is pinned by tests; edit docstrings, not
generated pages. Skills under `reactifact/skills/` are part of the public
surface and must move with API changes.

---

## 9. Non-goals

- No managed hosting/SaaS platform.
- No large pre-built agent/tool marketplace.
- No distributed worker-pool runtime in core; scale-out belongs to an external
  deployment layer.
- No return of legacy `Pipeline`/`BaseNode`/`Step`/`Group` authoring layers;
  old APIs live only in historical docs/fixtures and migration notes.

---

## 10. Implementation Status Appendix

State of the repository at the 0.41 development line (reviewed 2026-12-18).

| Area | Status |
| --- | --- |
| Typed Flow graph + native compiled scheduler | implemented — `Flow`/`FlowStage`/`Port`/`NodeHandle`, cached `CompiledFlow`, reactive dispatch, lifecycle ports, cases/joins, static validation |
| Stages | implemented — `flow.stage(...)`, `Stage`/`StagedSchedule`, wake/reopen policies, trace stage grouping |
| Context/Artifact/commits/provenance | implemented — versioned stores, atomic patches, relation graph, diff/branch/merge/compact/erase |
| Return-style results + effects escape hatch | implemented — models/`Artifact`/`Linked`/`Updated`/`Deleted`/`Human`/`Outbox`; `Effects` low-level slot |
| DI/resources | implemented — `Injected`, optional `ResourceKey`/`Annotated`, `Unscoped`, `RuntimeResources`, overrides |
| HITL/outbox/durability | implemented — `PendingQuestion`, `resume`, `PendingAction` dispatcher, sessions/kv/store, crash-resume tests |
| Tools/recipes/agent loops | implemented — `@tool`, `create_tool_agent`, `run_tool_loop`, recipes for memory, RAG, approval, plan/execute, reflection, cleanup, routing |
| A2A/MCP | implemented — A2A client/server/tool/remote node, MCP client/server with read-only context resources |
| Contracts/reference UI | implemented — static contracts/wiring/JSON/Markdown/dark web page with stages/nodes |
| Tracing/visualization | implemented — spans, steps, outputs/writes, stages, SQLite/Postgres/Langfuse/OTLP, `/traces` tree/waterfall/causal/diagram |
| Testing/eval | implemented — `ScenarioLab`/`Scenario`, faults/stubs, golden, pytest plugin, datasets/metrics/judges |
| Knowledge | optional, implemented — connectors/extractors/chunkers/indexes/retrieval/eval; extras remain optional |
| Legacy cleanup | complete in code — `_step`, `_group`, `_pipeline`, legacy node/group modules removed; docs/skills/reference/ADRs are being aligned in this branch |
