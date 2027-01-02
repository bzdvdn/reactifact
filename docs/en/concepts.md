# Concepts

This page is the current overview of reactifact's building blocks. The
architecture and contribution rules live in
[constitution.md](../constitution.md); accepted decisions are collected in
[Architecture decisions](../decisions/README.md).

## 1. Context

`Context` is the versioned working state. It stores typed artifacts, their
history (commits/patches) and provenance relations. `Context.resources` carries
what is *not* state: providers, sources, clients, authz, metrics, budgets.

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import FileSystemSource

ctx = Context(
    resources=RuntimeResources(
        sources={"docs": FileSystemSource("./docs")},
    )
)
```

| Capability | Purpose |
| --- | --- |
| `get` / `latest` / `list_artifacts` | query current typed state |
| `related(artifact_id, relation)` | walk the provenance graph |
| `pending_questions` / `resume` | HITL state |
| `announce(message, kind=…)` | ephemeral progress event for UI |
| `create / update / delete` | low-level direct state changes (nodes return changes instead) |
| `diff / checkout / branch / merge` | inspect, rewind or fork history |

## 2. Artifact

An `Artifact` is an immutable handle `(id, version, data, content_hash, …)` where
`data` is a Pydantic model. Every revision lives in the context's artifact
store; mutation means creating a new version.

```python
from pydantic import BaseModel


class Evidence(BaseModel):
    query_id: str
    source: str
    text: str
    score: float
```

Rules of thumb:

- Every artifact has a stable `id`. Prefer deterministic ids
  (`answer:{query_id}`, `ref:{stable_id}:{owner}`) for idempotency and links.
- `query_id` is the conventional owner key for one workflow turn.
- Never mutate `artifact.data`; return a new model/`Artifact`/`Updated` from a
  node.

## 3. Returned changes, Effects and Patch

The normal authoring surface is a **return value** from a Flow node: a Pydantic
model, `Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, `Outbox`, or a
list/tuple of them. The runtime compiles the change into one atomic `Patch`.

```python
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Artifact[Question], evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

`Effects` remains a low-level escape hatch for batched/conditional writes when
a node body needs handles before commit:

```python
# not-run: illustrative
from reactifact import Effects


async def run(context, effects: Effects) -> None:
    answer = effects.create(Answer(query_id=qid, text=text), id="answer:q1")
    answer.link("supported_by", evidence_id)
    effects.update(some_artifact, status="answered")
```

Compiled operations (`reactifact.patches`):

| Op | Meaning |
| --- | --- |
| `Create` | add/refresh an artifact (explicit id => refresh) |
| `Update` | new revision of an existing artifact |
| `Delete` | remove artifact + emit a `Deletion` marker |
| `Link` / `Unlink` | add/remove a provenance relation |

Parallel nodes write into separate effect slots; the runtime commits one patch
per node/generation, preserving atomicity and events.

HITL: return `Human[AnswerModel](question, kind=...)`; the runtime creates a
`PendingQuestion` and bridges the resumed answer into an `AnswerModel` artifact.

## 4. Flow (typed ports and nodes)

**`Flow`** is the single authoring object. It owns typed inputs, nodes, ports,
joins and terminal outputs:

```python
from reactifact import Flow

flow = Flow("repair")
message = flow.input(UserMsg)
collect = flow.node(collect_fn, inputs={"message": message}, name="collect")
plan = flow.node(plan_fn, inputs={"project": collect}, name="plan")
flow.output(plan)
```

- `flow.input(Model)` declares an external input port.
- `flow.node(fn, inputs={...}, name=...)` mounts a sync/async typed callable and
  returns a `NodeHandle`. Its return annotation is its output contract.
- A port is a wake contract: `.created` (default), `.updated`, `.changed`,
  `.deleted`, plus `.where(pred)`, `.debounce()`, `.readonly()`,
  `.subclasses()`.
- `node.case(Model)` selects one variant of a union result.
- `flow.chain(source, f1, f2, ...)` is linear wiring sugar: each step's single
  compatible unbound parameter is bound to the previous output; pass a
  pre-mounted `flow.node(..., inputs={...})` handle as a step to keep extra
  inputs or options. Ambiguous or missing parameter matches raise `TypeError`,
  and links still use the normal reactive `created` port semantics.
- `flow.fanout(source, f1, f2, ...)` mounts independent consumers of one source
  (returning handles in order); a pre-mounted `flow.node(...)` handle can carry
  extra inputs/options, and matches are auto-bound per branch. `stage.fanout`
  does the same inside a stage.
  See [Control flow: Command, Send and loops](control-flow.md) for the
  LangGraph-to-Flow equivalents (`Command(goto)` / `Send` / back-edges).
- `flow.any_of(a, b)` wakes on alternatives; `flow.join(a, b, key=...)` wakes
  once when every joined type exists for a key. A join lists each artifact type
  once; if two same-type artifacts with distinct ids share a key at runtime the
  default `on_duplicate="error"` raises `AmbiguousJoinError` (opt into
  `LatestBy(...)` or a selector only when precedence is an explicit rule).
  The error includes candidate versions/hashes plus node/event/run/generation
  and `context_sha256`; abort happens before commit/consume, so the same
  `Context`/session can be retried with a selector. Check the replay handle with
  `verify_replay_state(error, context)`: a `context_sha256` mismatch raises
  `ReplayStateMismatch`, whose `drift` lists missing, changed
  (version/content hash) and newly matching candidates. `allow_drift=True`
  requires a `reason` (optionally `actor`) and marks the result
  `fresh_after_drift`; call `record_replay_provenance(context, drift)` before
  retrying so `AuditReport.replays` distinguishes a true replay from an
  accepted-drift fresh run.
- `flow.stage(name, reopen=..., wake=...)` opens a named execution phase;
  declare its nodes through the returned stage (`with flow.stage("collect") as s:
  s.node(...)`) or pass it to recipes. Stages compile to `StagedSchedule`.
- `flow.output(port)` marks terminal artifacts; `flow.compile(config=...)`
  validates and returns an `Application`; `flow.run(seed)` runs a fresh context.
- A node accepts typed artifact parameters (`T`, `Artifact[T]`, `list[T]`,
  `list[Artifact[T]]`, `T | None`), injected resources, or `Context` when the
  body genuinely needs a context query/announcement.

Provenance defaults to `DERIVED_FROM` from the triggering/gating inputs; pass
`provenance=None` or return `Linked(...)` for explicit relations.

## 5. Recipes and composition

Common shapes are builder functions that mount on a Flow and return typed
port(s)/handle(s):

```python
from reactifact.recipes import add_router, add_status_transition, llm_step

answer = llm_step(flow, source=question, output=Answer, system="Answer briefly.")
task = add_router(flow, MyRouter(), source=request, name="router")
status = add_status_transition(
    flow,
    source=job.changed,
    next_status=lambda state: "done" if state.any(Answer) else None,
    terminal={"done"},
)
```

Other builders cover memory windows (`add_window_summarizer`,
`add_window_pruner`, `add_rolling_digest_summarizer`), conversation context
(`add_turn_context`), search/materialization (`add_search_sources`,
`add_materialize_doc`), cleanup (`add_cleanup_plan`, `add_scoped_cleanup`,
`add_keyed_cleanup`), seeding (`add_seed_request`, `add_seed_identity`),
approval (`add_approval_interpreter`, `add_approval_clarifier`,
`add_approval_gate`), plan/execute (`add_plan_execute`), reflection
(`add_reflection_loop`), tool agents (`create_tool_agent`), `map_reduce`,
`swarm`, and the core `reactifact.tools.ToolLoop`.

## 6. Provenance

Every derived artifact links to what produced it. The runtime records reads and
writes automatically; explicit links come from `Linked(...)` or the relation
argument of a recipe:

```text
Answer ──supported_by──► Claim ──derived_from──► Evidence ──extracted_from──► Doc
```

Core relations live in `RelationName` (`SUPPORTED_BY`, `DERIVED_FROM`,
`CALCULATED_FROM`, ...). App-specific edges are registered with
`register_relation("refund_of", include_in_audit=True) -> RelationSpec`; the
`RelationSpec` handle is accepted anywhere a relation is written, is stored as
its name string, and registered `include_in_audit=True` relations are followed
by `build_report()` by default. Unregistered relation names warn during
`flow.validate()` (`unregistered_relation`) and are recorded as trace
decisions for dynamic links; reading old persisted contexts stays tolerant.

Why it matters:

- **Explainability** — "show your sources" is a graph query, not model memory.
- **Scoring** — deterministic eval metrics traverse provenance structurally.
- **Auditing/replay** — traces and commits record who read/wrote what.

## Supporting pieces

- **`Budget` / `RunOutcome` / `RunStats`** — limit runs, iterations, seconds,
  tool calls, tokens and cost; cost needs an injected `pricer`.
- **`Event` / `EventType`** — change events that drive schedules; `announce`
  emits UI progress events, never committed artifacts.
- **`Session` / `SessionStore`** — durable per-chat context across requests;
  `Context.compact(...)` bounds history.
- **`Application`** — from `flow.compile(...)`; owns run/stream/chat/http/
  daemon/MCP transports and resource lifecycle.
- **`RunConfig`** — resources, budget, tracer/traces, concurrency, lifespan.

## Which API do I use?

A ladder: start at the top, descend only when needed.

| Need | Use |
| --- | --- |
| One typed transformation | `flow.node(fn, inputs={"x": port})` returning a model/`Artifact`/`Linked` |
| Linear A -> B -> C chain | `flow.chain(source, f1, f2, ...)` (auto-binds each step's compatible unbound input; `stage.chain(...)` inside a stage) |
| Parallel branches from one source | `flow.fanout(source, f1, f2, ...)` / `stage.fanout(...)` (ordered handles, auto-bound; combine with `join`/`any_of`) |
| Route a union result | `node.case(Model)` |
| Any-of / all-of fan-in | `flow.any_of(...)` / `flow.join(..., key=...)` |
| Lifecycle/filter/debounce/read-only/subclasses | port `.changed` / `.where` / `.debounce` / `.readonly` / `.subclasses` |
| Known pattern (memory, RAG, approval, plan, reflection, tools) | a `reactifact.recipes` builder |
| Low-level batched writes / queries | `Context`/`Effects` inside a node body, documented as escape hatch |
| Persisted conversation | `flow.compile(...).chat(...)` + `SessionStore` |
| Testing | `ScenarioLab(flow.compile(validate=False))` + `FakeLLM`/`ReplayLLM` |

### Streams

| Need | Use |
| --- | --- |
| Canonical chat UI | `ChatEvent` from `Chat.stream()` / `create_chat_router` |
| Live UI / token deltas | `RunEvent` from `Runtime.astream_events(stream_mode=...)` |
| Simple CLI/status | `ProgressEvent` / `context.announce(...)` |

### Persistence and memory

| Need | Use |
| --- | --- |
| Continue a conversation | `SessionStore` + `session_id` |
| Bound/summarize a transcript | `ChatMemory` / `add_window_pruner` / `add_rolling_digest_summarizer` |
| Remember cross-session facts | `MemoryStore` |
| Rewind/fork state | `Context` checkpoints / `context.branch()` + `merge()` |

### Resource ownership

`RuntimeResources.aclose()` closes `llm` and `embedder`, plus typed resources
registered with `owned=True` in reverse order; owned clients may implement async
`aclose()` or sync `close()`. Other resources (sources, shared clients, stores,
pools) stay app-owned and are closed by the app lifespan. A callable
`RunConfig.resources` factory owns each returned instance and closes it after
that scope; `Chat` does this per turn.
