# reactifact

**Auditable agents for Python.** Build **knowledge assistants** over docs,
spreadsheets and the web — where the path per question isn't a graph you can
draw. Every answer is computed, versioned and reproducible — not a string you
have to trust.

> **Is:** a Python library (3 core deps) · single-process · typed, versioned
> artifacts with provenance · deterministic replay · runs offline, no API key
> **Isn't:** a managed platform · a distributed task queue · a pre-built
> agent/tool marketplace

A question like *"why did infra costs jump in Q2?"* needs a spreadsheet, a policy
doc and a page off the web — and the *next* question needs a different subset.
Reactifact models that as a **typed `Flow` graph**: nodes are typed Python
callables, edges are typed artifact ports with lifecycle events, and optional
`flow.stage(...)` blocks order execution phases. You declare what artifacts exist
and what nodes consume/produce; the runtime derives dispatch from state — no
imperative `Command(goto=...)` and no single shared `TypedDict` to mutate. The
typed artifacts are the state. Every derived artifact links to what produced it
(`Answer —supported_by→ Evidence —extracted_from→ Doc`), so *"why did it say
that?"* is a query, not a guess — and the run is reproducible (`context_hash`)
and verifiable (`reactifact replay --verify`).

<details>
<summary><strong>If you know FastAPI…</strong> — typed models, dependency injection and a test client, without HTTP being mandatory</summary>

The shape is familiar: typed models, an app object, injected dependencies and a
test client. The difference is that handlers react to state changes, not to
URLs.

| FastAPI | reactifact |
| --- | --- |
| `FastAPI()` / `APIRouter` | `flow.compile()` / `Application` |
| pydantic request/response models | typed input/output artifacts |
| typed endpoint signature | `Flow.node(...)` + return annotation |
| `Depends` / dependency overrides | typed params from `RuntimeResources` / `app.override(...)` |
| `TestClient` | `app.test_client()` / `Chat.test_client()` |
| HTTP request → handler | state change → matching steps |

Not everything transfers: HTTP is optional, one artifact can wake several
steps, and a turn can pause for a human (`PendingQuestion`). But for “typed app
with DI”, it is a much closer mental model than a task queue.
</details>

**Recent (0.47.0)** — additive operational layer: `ToolPolicy` → HITL,
quarantine review queue and retention, PostgreSQL effect ledger/outbox,
token-aware compaction, shared `PostgresPool`, trace-to-test ergonomics,
attestation/source/warehouse adapters, `ToolPacing`, and `flow.chain`/`flow.fanout`
typed wiring sugar. No breaking changes; see the
[CHANGELOG](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

## Choose your path

| I want to… | Start with | Then |
| --- | --- | --- |
| See it run (no API key) | `reactifact demo` | [Quickstart](quickstart.md) |
| Verify the reliability claims | `uv run python -m examples.reliability_proof` | [Replay](replay.md), [Durability](durability.md), [Claims](claims.md) |
| Build a knowledge assistant | [Knowledge base](knowledge.md) + recipes `add_search_sources`/`add_materialize_doc` / `examples/knowledge_formats` | [Sources](sources.md), [Examples](examples.md) |
| Run experiments with agents | [Branching](branching.md) + `forklab` example | [Eval](eval.md), [Replay](replay.md) |
| Fork a checkpoint and diff alternatives | `uv run python -m examples.fork_and_diff` | [Branching](branching.md), [Replay](replay.md) |
| Build a web app | `reactifact new app my-app` + [Quickstart](quickstart.md) | [Chat](chat.md), [FastAPI template](https://github.com/bzdvdn/reactifact/tree/master/reactifact/templates/fastapi_chat) |
| Use it in existing code | [Quickstart](quickstart.md) + `recipes.llm_step` | [Concepts](concepts.md), [Effects](effects.md) |
| Understand the model | [Why reactifact](why-reactifact.md) | [Concepts](concepts.md), [Comparison](comparison.md) |
| Operate/debug a run | [Observability](observability.md) | [Replay](replay.md), [CLI](viz.md) |

## On top: a provable answer

[`examples/fintech_audit`](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit) — a transactions CSV, a
budget CSV and a policy doc, **no API key**. The model never computes the number;
plain Python does, and the answer is linked to its evidence:

```text
variance vs budget: +12.5%   ($45,000 actual vs $40,000 budget, 10% policy threshold → over)
answer sha256 5461290d…  ·  context sha256 24449f6f…

re-running the pipeline hashes identically — or verify a saved run:
  reactifact replay <store> --session <id> --verify 24449f6f…
```

![fintech_audit demo: the variance, the answer, and the reproducible context hash — a second run prints the same hash.](../img/fintech-audit-short.gif)

For a single offline proof of provenance + deterministic replay, outbox
redelivery, and trace → redacted regression scenario, run
`uv run python -m examples.reliability_proof` (source:
[`examples/reliability_proof.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/reliability_proof.py)).

## How it works

```text
                                   EVENT (created/updated)
                                          │
                                          ▼
CONTEXT ───────► ARTIFACTS ──► NODES REACT ──effects──► EFFECTS
   ▲                 │                                            │
   │                 │                                            │  compile
   └────── CONTEXT' ◄────────────────┘ PATCH ◄────────────────────┘
```

You describe *what data exists*, *what artifacts exist*, and *what agents can do
with them*. The runtime does the plumbing.

## The mental model

| Traditional agent | reactifact |
| --- | --- |
| A program follows a graph / plan | Nodes **react** to state changes |
| Messages are strings | **Typed artifacts** (`Claim`, `Evidence`, `Answer`, …) |
| Orchestration is explicit | Orchestration **falls out of the state** |
| A unit of work *returns* a change | A node **returns typed artifacts** (`Effects` is the low-level escape hatch) — the runtime compiles one patch |
| Retries/rollback are manual | Context is **versioned** (git-like commits, diff, checkout/at) |
| "Who produced this?" is lost | **Provenance** links every derived artifact to its inputs |

## Why effects instead of "return a change"?

At the heart of the loop is how a step makes a change. Many frameworks ask a
unit of work to *return* its result, and some orchestrator applies it. reactifact
inverts authorship: a step **states what should change** via `effects`
(create / update / delete / link / upsert); the runtime compiles the effect set into one
atomic patch — the whole step lands (or none of it does).

```python
async def run(self, doc: Document, turn: Turn, effects: Effects) -> Answer:
    evidence = effects.create(Evidence(...), id="evidence:q1")
    answer = effects.create(Answer(...), id="answer:q1")
    evidence.link("extracted_from", doc)
    answer.link("supported_by", evidence)
    effects.update(turn, status="answered")
    return answer
```

Because handles are objects, not ids, one statement can reference the artifact
created by another — and because the runtime owns the compilation, you never
assemble a `Patch` by hand. Human-in-the-loop is just another effect
(`Ask(...)`). See [Why reactifact](why-reactifact.md) for the full argument,
and [The step contract](effects.md) for details.

## Why artifacts instead of messages?

Messages are opaque; artifacts are inspectable. An `Evidence` object knows its
text, its source, and its score. Because every artifact carries provenance, the
runtime can answer *"why did the agent say that?"* by walking the links
`Answer —supported_by→ Claim —derived_from→ Evidence —extracted_from→ Doc`.

## Why versioned context?

Every run is a commit. That gives you:

- **Diff** — exactly what changed between two turns.
- **Rollback** — undo a bad step and re-run from a clean state.
- **Deterministic replays** — the same history reproduces the same result.
- **Inspectability** — a full, queryable history of everything that happened.

## Requires

- Python 3.11–3.14 (`.venv` is managed by `uv`; CI runs the full suite on all four).
- `pydantic` for artifact models; FastAPI/uvicorn only for the web demos.

## Quick start

Two agents, no graph edge declared between them — the second reacts because the
first one's output exists, and the answer carries *proof* of where it came from:

```python
from pydantic import BaseModel

from reactifact import (
    Artifact, Budget, Context, Flow, Linked, RunConfig, RuntimeResources, SUPPORTED_BY,
)


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


DOCS = {
    "refund": "Refunds are available within 14 days of purchase.",
    "pricing": "The Pro plan is $49/month, billed annually.",
}


def find_evidence(question: Question) -> Evidence | None:
    hit = next((v for k, v in DOCS.items() if k in question.text.lower()), None)
    return Evidence(text=hit) if hit is not None else None


def answer_from_evidence(evidence: Artifact[Evidence]) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=evidence.data.text), id=f"answer:{evidence.id}"),
        links=((SUPPORTED_BY, evidence),),
    )


flow = Flow("qa")
question = flow.input(Question)
evidence = flow.node(find_evidence, inputs={"question": question}, name="find_evidence")
answer = flow.node(
    answer_from_evidence,
    inputs={"evidence": evidence},
    name="answer_from_evidence",
)
flow.output(answer)
app = flow.compile(config=RunConfig(budget=Budget(max_runs=10)))

ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="what's your refund policy?"))
app.run_context(ctx)

result = ctx.latest(Answer)
evidence_artifact = ctx.related(result.id, "supported_by")[0]
print(result.data.text)
print("supported_by:", evidence_artifact.data.text)
```

That is the whole loop: **create an artifact → agents react → a patch is applied
→ the context version advances**. Everything else in this documentation builds
on that loop.

Ready for something closer to a real app? [Quickstart](quickstart.md) has
three runnable, verified snippets — a tool-calling agent, retrieval over your
own docs, a session-persisted chat bot — each pointing at the full example
it's trimmed from.

## Where to go next

**Understand the idea**

- [Why reactifact](why-reactifact.md) — the *design argument*: why effects, why no
  graph, why determinism, why versioned state.
- [Comparison](comparison.md) — reactifact vs LangGraph/CrewAI, feature by
  feature, and when *not* to use reactifact.
- [Concepts](concepts.md) — Context, Artifact, Patch, Flow, nodes/ports.

**Build with it**

- [Quickstart](quickstart.md) — three runnable snippets: tool-calling agent,
  retrieval over your docs, session-persisted chat bot.
- [Sources](sources.md) — where agents get information from.
- [Providers](providers.md) — wiring an LLM/embedder/image/speech provider
  into `RuntimeResources`.
- [Recipes](recipes.md) — ready-made search fan-out, ref materialization,
  lifecycle state machines.
- [Patterns](patterns.md) — reusable shapes (reflection, map-reduce,
  supervisor, …), each backed by a concrete example.

**Operate it**

- [Observability](observability.md) — every run traces agent spans,
  reads/writes, LLM calls; offline dashboard, or ship to Langfuse/Postgres.
- [Durability & resume](durability.md) — a session-backed run survives a
  process restart; what "at-least-once" means and how to make produces
  idempotent.
- [Logging](observability.md#logging) — correlated structured logs
  (`configure_logging()`); records carry `run_id`/`session_id`, with
  `generation`/`agent` scoped to their work.
- [Deadlines & shutdown](durability.md#deadlines-graceful-shutdown-in-flight-runs)
  — hard `max_seconds`, `request_stop()`/`ashutdown()`, `active_runs()` readiness.
- [Troubleshooting](troubleshooting.md) — "my agent didn't run" / "ran twice" /
  "the run stopped early" — organized by symptom, not by feature.
- [Evaluation](eval.md) — multi-level scoring over the final `Context`
  (evidence quality, provenance grounding, calculation correctness, …).
- [Branching & merge](branching.md) — fork state, explore alternatives,
  three-way merge with explicit conflicts.
- [Replay](replay.md) — reconstruct *why* the agent answered, deterministically,
  without re-running agents.
- [Visualization & CLI](viz.md) — Mermaid diagrams of the artifact graph and
  a run's trace; the `reactifact` command-line tools.
- [API reference](api.md) — every top-level symbol, one line each.

**See it run**

- [Examples](examples.md) — thirteen runnable examples you can run.
- [Port matrix](port-matrix.md) — which classic LangGraph/CrewAI/DSPy pattern
  maps to which example.
- [Design notes](design-notes/adaptive.md) — deeper rationale for the
  adaptive [scheduler](design-notes/adaptive.md) and the
  [effects → Patch](design-notes/patches.md) compilation model.