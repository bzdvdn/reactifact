# Reactifact

**Auditable agents for Python.** Declare typed Pydantic artifacts and ordinary
Python nodes; Reactifact derives the path from state, commits one atomic patch
per node, links every answer to its inputs, and records a `context_sha256` you
can replay deterministically. Offline, three core dependencies, no API key.

[English](index.md) · [Русский](../ru/index.md)

<p align="center">
  <img src="../img/reactifact-flow-hero-047.gif" alt="Reactifact 0.47: state, chain, fanout, node and receipt" width="900">
</p>

> **Is:** a Python library (3 core deps) · single-process · typed, versioned
> artifacts with provenance · deterministic replay · scenarios, evals and
> traces in the box · optional code-first knowledge base
>
> **Isn't:** a managed platform · a distributed task queue · a pre-built
> agent/tool marketplace

## Try it in 30 seconds

```bash
pip install reactifact
reactifact demo                 # computed answer + provenance + same hash on rerun
reactifact new agent my-agent   # or: reactifact new app my-app
```

`reactifact demo` runs offline with no model calls. From a repository checkout,
the reliability proof shows provenance, redelivery safety and trace-to-test:

```bash
uv run python -m examples.reliability_proof
```

```text
1. provenance + deterministic replay
   answer: approve ORD-1042 · why: Answer -> supported_by -> approve
   context sha256: 9df6690f... · second run: same hash
2. crash after an effect -> redelivery
   action=dispatched intent=succeeded external_calls=0 ledger_attempts=1
3. trace -> redacted regression scenario
   redacted token: [redacted] · verified run: HELLO
```

Read the details: [Replay](replay.md), [Durability & crash recovery](durability.md),
[Observability](observability.md), and the [claim-to-test map](claims.md).

## Why Reactifact

- **Typed `Flow` graph, not a mutable state dict.** Nodes are typed Python
  callables; edges are typed artifact ports with lifecycle events. Dispatch is
  derived from which artifacts exist — no `Command(goto=...)`, no hidden state
  keys.
- **Proof, not logs.** Every derived artifact links to its inputs, every answer
  carries a context hash, and a rerun can be verified by hash.
- **The whole loop is built in.** Contracts and expectations, versioned
  branch/merge, HITL as resumable state, `ScenarioLab`, dataset evals, traces,
  replay and a contracts page live in the same runtime.
- **One definition, many surfaces.** The same `Flow` runs as a library, CLI,
  HTTP service, chat, daemon or MCP server.

If you know FastAPI, the shape is familiar — typed models, DI, an app object and
a test client — but handlers react to state changes rather than URLs. If you
know LangGraph, [Control flow](control-flow.md) maps `Command` / `Send` /
interrupts / checkpoints to Reactifact primitives.

## Choose your path

| I want to… | Start here | Then |
| --- | --- | --- |
| Run it now (no API key) | `reactifact demo` | [Quickstart](quickstart.md), [Cookbook](cookbook.md) |
| Verify the reliability claims | `uv run python -m examples.reliability_proof` | [Replay](replay.md), [Durability](durability.md), [Claims](claims.md) |
| Learn the current API | [Concepts](concepts.md), [Control flow](control-flow.md) | [Cookbook](cookbook.md), [Patterns](patterns.md) |
| Build a knowledge assistant | [Knowledge base](knowledge.md) + `examples/knowledge_formats` | [Sources](sources.md), [Examples](examples.md) |
| Add tools / approvals / HITL | [Quickstart §1](quickstart.md#1-a-tool-calling-agent-with-human-in-the-loop) | [Patterns](patterns.md), [Recipes](recipes.md) |
| Test and evaluate an agent | [Testing](testing.md), [Evaluation](eval.md) | [Replay](replay.md), [Claims](claims.md) |
| Debug a production run | [Observability](observability.md) | [Traces](observability.md), [Replay](replay.md), [Visibility & CLI](viz.md) |
| Fork a checkpoint and compare | `uv run python -m examples.fork_and_diff` | [Branching](branching.md), [Replay](replay.md) |
| Use docs with a coding agent | [Use docs with coding agents](ai-docs.md) | `reactifact skills install`, [`llms.txt`](../llms.txt) |
| Compare with other frameworks | [Why reactifact](why-reactifact.md) | [Comparison](comparison.md), [Control flow](control-flow.md) |

## What's inside

| Task | What Reactifact gives you |
| --- | --- |
| typed orchestration | `Flow`, `flow.node`, `flow.chain`, `flow.fanout`, `flow.join`, stages |
| human approval / HITL | `PendingQuestion`, `Human[T]`, `Chat.respond`, typed answers over `/api/chat/answer` |
| tool policies & safety | `ToolPolicy`, `ToolUseHITL`, `ToolPacing`, guardrails, expectations, waivers, quarantine |
| durable runs & side effects | sessions, checkpoints, outbox, `EffectLedger` / `PostgresEffectLedger`, `LedgerOutboxDispatcher` |
| audit & provenance | `context_sha256`, `build_report`, `context.why/sources/related`, capture attestations |
| deterministic replay | replay verification, `verify_replay_state`, `TraceScenario`, golden scenarios |
| evals & testing | `ScenarioLab`, dataset evals, metrics, LLM judge, `reactifact check` |
| observability | trace store (SQLite/PostgreSQL), `/traces` dashboard, SSE live updates, contracts page, snapshot/diff, compare runs |
| integrations | MCP client/server, A2A, FastAPI, PostgreSQL, SQLite, knowledge/RAG |
| deployment | CLI, `reactifact new app/daemon`, chat, HTTP, daemon, MCP and A2A adapters |

## On top: a provable answer

[`examples/fintech_audit`](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit) — a transactions CSV, a
budget CSV and a policy doc, no API key. The model never computes the number;
plain Python does, and the answer is linked to its evidence:

```bash
uv run python -m examples.fintech_audit.main --brief
```

```text
variance vs budget: +12.5%   ($45,000 actual vs $40,000 budget, 10% policy threshold -> over)
answer sha256 5461290d…  ·  context sha256 24449f6f…
re-running the pipeline hashes identically — or verify a saved run:
  reactifact replay <store> --session <id> --verify 24449f6f…
```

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

You describe *what data exists*, *what artifacts exist*, and *what nodes can do
with them*. The runtime derives dispatch, commits one patch, and records the
receipt. Read [Concepts](concepts.md) for the mental model and
[Why reactifact](why-reactifact.md) for the full design argument.

## Documentation map

- **Start:** [Quickstart](quickstart.md), [Concepts](concepts.md), [Control flow](control-flow.md), [Cookbook](cookbook.md)
- **Build:** [Effects](effects.md), [Sources](sources.md), [Knowledge](knowledge.md), [Providers](providers.md), [Recipes](recipes.md), [Patterns](patterns.md), [Evaluation](eval.md), [Safety](safety.md), [Testing](testing.md), [MCP](mcp.md), [A2A](a2a.md)
- **Operate:** [Execution model](scheduler-semantics.md), [Observability](observability.md), [Durability](durability.md), [Branching](branching.md), [Replay](replay.md), [Sandbox](sandbox.md), [CLI](viz.md), [Troubleshooting](troubleshooting.md)
- **Reference:** [API](api.md), [auto-generated reference](../reference/index.md), [Examples](examples.md), [Claims](claims.md), [API stability](api-stability.md)
- **Compare & migrate:** [Why reactifact](why-reactifact.md), [Comparison](comparison.md), [Migrating](migrating.md), [Port matrix](port-matrix.md)
- **For coding agents:** [Use docs with coding agents](ai-docs.md), [`llms.txt`](../llms.txt)
