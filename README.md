<p align="center">
  <a href="https://bzdvdn.github.io/reactifact/">
    <img src="docs/img/reactifact-mark-animated.gif" alt="Reactifact animated logo" width="120" height="120">
  </a>
</p>

<h1 align="center">Reactifact</h1>

<p align="center"><strong>Typed Flow graphs for auditable Python agents</strong></p>

Reactifact is a Python runtime for **auditable agent graphs**. A `Flow` is a
graph — but instead of hand-wiring imperative edges and mutating one shared
state dict, you declare typed Python nodes, typed Pydantic artifacts and
optional stages. The runtime derives execution from artifact state, commits one
atomic patch per node, links every answer to its inputs, and records a
`context_sha256` you can replay deterministically.

When an agent gives a wrong answer or a retried job fires twice, “trust the
logs” is not enough. Reactifact makes every run a receipt: typed artifacts,
queryable provenance, deterministic replay, and regression scenarios from real
traces — local-first, with three core dependencies and no API key.

[![CI](https://github.com/bzdvdn/reactifact/actions/workflows/ci.yml/badge.svg)](https://github.com/bzdvdn/reactifact/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/bzdvdn/reactifact/graph/badge.svg)](https://codecov.io/gh/bzdvdn/reactifact)
[![PyPI](https://img.shields.io/pypi/v/reactifact)](https://pypi.org/project/reactifact/)
[![Python versions](https://img.shields.io/pypi/pyversions/reactifact)](https://pypi.org/project/reactifact/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Ask DeepWiki](docs/img/deepwiki.svg)](https://deepwiki.com/bzdvdn/reactifact)
[![Docs](https://img.shields.io/badge/docs-bzdvdn.github.io%2Freactifact-blue)](https://bzdvdn.github.io/reactifact/)

**[Docs](https://bzdvdn.github.io/reactifact/)** · **[Quickstart](docs/en/quickstart.md)** ·
**[Examples](#examples-in-repo-not-shipped)** · **[Reliability proof](#proof-you-can-run)** ·
**[Comparison](docs/en/comparison.md)** · **[Changelog](CHANGELOG.md)**

> **Is:** a Python library (3 core deps) · single-process · typed, versioned artifacts with provenance · deterministic replay · scenarios + evals + traces in the box · optional code-first knowledge base · runs offline, no API key
> **Isn't:** a managed platform · a distributed task queue · a pre-built agent/tool marketplace

## Proof you can run

No API key, no network. The repo ships a single offline proof script for the
three claims that matter most:

```bash
pip install reactifact
reactifact demo                      # computed answer + provenance + same hash on rerun

# from a repo checkout:
uv run python -m examples.reliability_proof
```

```text
1. provenance + deterministic replay
   answer:         approve ORD-1042
   why:            Answer -> supported_by -> approve
   context sha256: 9df6690f...  second run: same hash (True)

2. crash after an effect -> redelivery
   action=dispatched intent=succeeded external_calls=0 ledger_attempts=1

3. trace -> redacted regression scenario
   redacted token: [redacted]
   written types:  PromptOutput
   verified run:   HELLO (True)
```

| Guarantee | Verify it |
| --- | --- |
| every answer links to its inputs | `examples/reliability_proof.py`; `context.related(answer.id, "supported_by")` |
| a rerun is deterministic | `reactifact demo`; `examples/reliability_proof.py` prints the same `context_sha256` |
| a redelivered side effect is not repeated | `examples/reliability_proof.py`; [`examples/outbox`](examples/outbox) (`EffectLedger` + `LedgerOutboxDispatcher`) |
| a production trace becomes a regression test | `examples/reliability_proof.py`; `reactifact scenario --from-trace ...` |
| fork a checkpoint and structurally diff alternatives | `examples/fork_and_diff.py` (`checkpoint -> forks -> diff`, no shared-prefix re-run) |
| contracts fail before a run | `reactifact check app.flow:build_flow` |
| tests run without an API key | `FakeLLM`, `ReplayLLM`, `ScenarioLab` |
| traces and replay stay local | `reactifact trace`, `reactifact replay` |

Read the details behind these claims: [Replay](docs/en/replay.md),
[Durability & crash recovery](docs/en/durability.md),
[Observability](docs/en/observability.md), and the
[claim-to-test map](docs/en/claims.md).

## What's inside

| Task | What Reactifact gives you |
| --- | --- |
| typed orchestration | `Flow`, `flow.node`, `flow.chain`, `flow.fanout`, `flow.join`, stages |
| human approval / HITL | `PendingQuestion`, `Human[T]`, `Chat.respond`, typed answers over `/api/chat/answer` |
| tool policies & safety | `ToolPolicy`, `ToolUseHITL`, `ToolPacing`, guardrails, expectations, waivers, quarantine |
| durable runs & side effects | sessions, checkpoints, outbox, `EffectLedger` / `PostgresEffectLedger`, `LedgerOutboxDispatcher` |
| audit & provenance | `context_sha256`, `build_report`, `context.why/sources/related`, signed/attested captures |
| deterministic replay | replay verification, `verify_replay_state`, `TraceScenario`, golden scenarios |
| evals & testing | `ScenarioLab`, dataset evals, metrics, LLM judge, `reactifact check` |
| observability | trace store (SQLite/PostgreSQL), `/traces` dashboard, SSE live updates, contracts page, snapshot/diff, compare runs |
| integrations | MCP client/server, A2A, FastAPI, PostgreSQL, SQLite, knowledge/RAG |
| deployment | CLI, `reactifact new app/daemon`, chat, HTTP, daemon, MCP and A2A adapters |

## The three things that matter

- **A typed `Flow` graph, not an imperative orchestration graph.** `Flow.node`
  callables declare typed inputs and return annotations, `flow.stage(...)` orders
  execution phases, and ports select lifecycle events (`created` / `updated` /
  `changed` / `deleted`). `any_of`, `join` and typed cases cover fan-out, joins
  and branches. The runtime derives dispatch from which artifacts exist — no
  `Command(goto=...)` to maintain and no shared state dict to mutate.
- **Proof, not logs.** Every derived artifact links to its inputs, every answer
  carries the context hash, and a finished run replays deterministically.
  “Why did it say that?” is a query, not a guess.
- **The whole loop is built in.** Contracts, stages, versioned branch/merge,
  HITL as resumable state, `ScenarioLab`, dataset evals, traces and replay live
  in the same runtime — no second stack for testing or observability.

If you know LangGraph, the graph shape is familiar — nodes, edges, cycles,
checkpoints — but Reactifact makes the graph typed artifacts all the way down:
lifecycle-aware ports, staged execution, a git-like `Context`, queryable
provenance, built-in contracts/scenarios/evals and a deterministic run
receipt. See the [comparison](docs/en/comparison.md).

**Recent (0.47.0)** — the production loop hardened without breaking changes:
`ToolPolicy` → HITL bridge, contracts schema v2 review views, explicit
quarantine disposition/retention with a `/hitl` review queue, PostgreSQL
effect ledger + outbox dispatcher, warehouse table-snapshot receipts,
token-aware context/history compaction, shared `PostgresPool`, trace-to-test
fixture filters/redaction, HMAC/HTTP attestation verifiers, JSON/SQLite sources
and live warehouse adapters, `ToolPacing` rate limits/circuit breakers,
provider token counters, live SSE trace updates with multi-run compare and
grouping, and `flow.chain`/`flow.fanout` typed wiring sugar. See
[CHANGELOG.md](CHANGELOG.md) and [Roadmap](docs/roadmap.md).

<p align="center">
  <img src="docs/img/reactifact-flow-hero.gif" alt="Reactifact Flow runtime: typed Flow stages and an auditable trace receipt with typed outputs, steps and replay hash" width="1000">
</p>

## Sixty seconds, no API key

Python 3.11+. The core has three dependencies (`pydantic`, `httpx`,
`python-dotenv`).

```bash
pip install reactifact          # or: uv add reactifact
reactifact demo                 # ~3 seconds; --plain disables colour
pip install "reactifact[web]"   # + FastAPI/uvicorn for the browser demo
reactifact demo --web           # answer, provenance, contracts, traces
# no install yet? uvx reactifact demo
```

```text
reactifact demo — computed, cited, reproducible

question What is the Q2 cloud spend variance, and does policy require approval?
sources  transactions.csv (6 rows) · budget.csv (2 rows) · policy.md

answer   Q2 cloud spend was $45,000 against a $40,000 budget (+12.5%) — exceeds the 10%
         policy threshold. CFO approval is required before the quarter is
         closed.

computed cloud spend $45,000 (2026-04 $12,000, 2026-05 $15,000, 2026-06 $18,000)
policy   threshold 10% → approval required
citations budget.csv, transactions.csv, policy.md

provenance (context.related / context.sources)
  Answer    → derived_from  → Question
  Answer    → supported_by  → Variance, Spend, budget.csv, policy.md
  Variance  → calculated_from → Spend, budget.csv
  Spend     → calculated_from → transactions.csv

context sha256 ab4de1d1a5d62233e18d7e1b530595003b0722440594b266cd4a05057b743365
re-run         identical ✓
```

Three typed `Flow` nodes, none of which imports another by name: they declare
their inputs and results, and the runtime derives the order from state.
The figures come from plain Python, and both the answer and the numbers carry
the hash of the exact state that produced them. The whole demo lives in
[`reactifact/demo.py`](reactifact/demo.py).

`demo --web` serves the same run at `/` with the provenance graph, plus
`/contracts`, `/traces`, `/api/demo` and `/docs`. No API key, in-memory traces.

![reactifact demo --web: dark answer dashboard, contracts page, trace graph and trace detail with typed outputs and steps](docs/img/demo-web.gif)

## A real agent: the refund example

[`examples/support`](examples/support) is the production-shaped version of the
same idea: a typed `Question` fans out into `fetch_order` (a `@tool`) and
`retrieve_policy`, a `Join` waits for both, `decide` computes the refund in
Python, and a manager approval arrives as the next chat turn. The LLM is
optional and only phrases the verified answer — the amount never comes from the
model.

![Northstar support: refund question, manager approval card, decision context and the trace tree with reads, outputs, steps and nested knowledge operations](docs/img/support-demo.gif)

```bash
uv run python -m examples.support.web   # chat UI + /traces + /contracts
```

Full walkthrough: [`examples/support/README.md`](examples/support/README.md).

## One Flow, four surfaces

The same typed `Flow` runs as a library, CLI, HTTP service, daemon or MCP tool.
Web and MCP are adapters, not the core.

```python
from reactifact import Flow, RunConfig

flow = Flow("qa")
question = flow.input(Question)
with flow.stage("answer") as s:
    answer_port = s.node(answer, inputs={"question": question}, name="answer")
flow.output(answer_port)
app = flow.compile(config=RunConfig(traces=True))

app.pipeline                             # the compiled Flow definition
app.run(seed)                            # library
http = app.http()                        # /run, /stream, /docs, /contracts, /traces
```

`flow.compile()` validates the wiring and freezes it; `app.pipeline` remains
the inspectable compiled `Flow` definition (`validate()`, `describe()`,
`mermaid()`).
Nodes are typed callables wired with explicit ports; `.where(...)` adds a
condition, `.changed`/`.updated` selects a lifecycle event, `flow.join(...)`
waits for correlated artifact types, and `flow.branch(...)` routes variants.

| Surface | One line |
| --- | --- |
| **CLI** | `reactifact run app:pipeline "hello"` |
| **HTTP** | `app.http()` — typed `/run`, SSE `/stream`, OpenAPI `/docs` |
| **Daemon** | `app.daemon(seed_source=next_tick, interval=60).serve()` |
| **MCP** | `create_mcp_server([app.as_tool()])` |

Need sessions and history? `app.chat(store="sessions.db").http()` adds
`/chat/stream` plus `/runs/{id}`; pass `ChatRoutes(invoke="/chat",
history="/chat/history", clear="/chat/clear")` for the DEVOPS-style paths.

## HITL is just the next chat turn

Approval is a `PendingQuestion`, not a separate service. Ask from a typed Flow
node, let `Chat` report `waiting`, and the next user message resumes the same
flow. Free-text approvals go through the approval recipe, which parses explicit
yes/no deterministically and falls back to an optional LLM:

```python
import asyncio

from pydantic import BaseModel
from reactifact import Flow, PendingQuestion
from reactifact.interrupt import QuestionKind
from reactifact.recipes import ApprovalDecision, add_approval_interpreter


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def ask(question: Question) -> PendingQuestion:
    return PendingQuestion(
        question=f"Deploy {question.text!r} to production?",
        kind=QuestionKind.APPROVAL,
    )


async def finish(decision: ApprovalDecision, question: Question) -> Answer | None:
    if not decision.allows():
        return Answer(text="Deployment cancelled.")
    return Answer(text=f"Deployed {question.text!r}.")


flow = Flow("qa", allow_cycles=[PendingQuestion, ApprovalDecision])
question = flow.input(Question)
asked = flow.node(ask, inputs={"question": question}, name="ask")
decision = add_approval_interpreter(flow, source=asked.changed, name="interpret")
flow.output(
    flow.node(
        finish,
        inputs={"decision": decision, "question": question.readonly()},
        name="finish",
    )
)


async def main() -> None:
    chat = flow.compile().chat(store="sessions.db", resume_pending=True)
    await chat.invoke("ship it")        # {"waiting": True, "question": {...}}
    await chat.invoke("yes, ship it")   # resumes the same PendingQuestion


asyncio.run(main())
```

The `message` payload carries the structured question (`id`, `kind`, `schema`,
`notes`), and `Chat.history` shows a `waiting: true` message across reloads.
There is no `/hitl` endpoint: `Chat.http()` keeps the normal
`/chat`, `/chat/stream` and history contract, so the answer is just another turn.
`Flow` stays stateless; when it needs a person, wrap it in `Chat`.

For a **typed** answer instead of free text, return `Human[AnswerModel]`:

```python
from pydantic import BaseModel
from reactifact import Flow, Human


class Approval(BaseModel):
    approved: bool


async def ask(question: Question) -> Human[Approval]:
    return Human(f"Deploy {question.text!r} to production?", kind="approval")


flow = Flow("approval")
question = flow.input(Question)
approval = flow.node(ask, inputs={"question": question}, name="ask")
flow.output(approval.case(Approval))

# Resume from a form/API with a typed value (or mapping):
# ctx.resume(pending.id, {"approved": True})
```

`Human[AnswerModel]` creates a `PendingQuestion` whose `resolution_schema` is
the model schema; the runtime bridges the typed answer into an `AnswerModel`
artifact. Plain `Chat(resume_pending=True)` text is not automatically parsed
into a model — use the approval recipe above for free-text chat, or resume a
`Human[...]` question with a model/mapping from a form or API:
`await chat.respond(session_id, question_id, {"approved": True})` (or
`POST /api/chat/answer`) validates the answer against `resolution_schema`
before resuming.

`classify_approval` / `add_approval_interpreter` include a deterministic yes/no
parser plus an optional LLM fallback; `ApprovalPolicy` is the single place for
custom prompts, few-shot examples, domain vocabulary and the confidence
threshold. `ApprovalDecision` records `policy_hash`, and downstream code still
checks `decision.allows(min_confidence=0.8)` — ambiguity never auto-approves.

LLM calls are provider methods: a step takes `llm: LLMProvider` and calls
`llm.structured` / `llm.reply` — see [An agent step](#an-agent-step).

## Define a step, run it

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
answer_port = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(answer_port)
app = flow.compile()

result = app.run(Question(text="why did cloud spend jump in Q2?"))

print(result.latest(Answer).data.text)
print(result.hash)                              # reproducible fingerprint
```

`Flow` owns the typed-port wiring and definition (seed/answer types), and
`Application` owns resources and execution and builds a fresh `Context` +
runtime per run. A node reads its typed parameters as artifact ports or
injected collaborators. The CLI is the same compiled flow:

```bash
reactifact run app:pipeline "why did cloud spend jump in Q2?"
```

`run` writes `.reactifact/traces.db` by default; `reactifact trace` renders the
latest run. Use `--no-trace` to skip it.

### An agent step

A step can take an `LLMProvider`; the runtime injects it, so the wiring does not
change:

```python
from reactifact import LLMProvider


class Draft(BaseModel):
    text: str
    citations: list[str] = []


async def draft(question: Question, llm: LLMProvider) -> Draft:
    draft = await llm.structured(Draft, user=question.text)
    if draft is None:
        raise ValueError("the model did not return a valid Draft")
    return draft
```

`llm.structured` returns a **validated artifact**, not a string, so the next
step reads `Draft` fields directly. `FakeLLM` and `ReplayLLM` keep it testable
without a key.

The production shape is stricter: **the model phrases, the code owns the
facts.** In the refund example the amount is computed and checked before the
model sees it, and a reply is accepted only if it preserves the order id and the
exact amount:

```python
from examples.support.models import Decision, Reply   # models from the refund example


async def compose(decision: Decision, llm: LLMProvider) -> Reply:
    text = await llm.reply(
        system="Phrase the verified answer. Do not change the amount.",
        user=decision.model_dump_json(),
    ) or ""
    return Reply(
        order_id=decision.order_id,
        text=text,
        amount=decision.amount,   # the number stays computed
        approved=decision.approved,
    )
```

## The loop is built in

Start with a contract, test the agent, gate a dataset, then inspect the run that
actually happened:

| Stage | Built in |
| --- | --- |
| **Design** | `flow.validate()` / `.describe()`, contracts page, `reactifact validate` |
| **Test** | `ScenarioLab(Application(...))`, `@scenario`, tool faults, record/replay, `check --scenarios` |
| **Evaluate** | `Dataset` + deterministic metrics + LLM judge, `check --evals`, online eval |
| **Observe** | typed `TraceStore`, spans, reads/writes, provenance, usage/error rollups, artifact history, run comparison, `/traces` dashboard |
| **Debug** | `reactifact trace`, `replay`, `branch`, `diff`, context hashes |

One CI command:

```bash
reactifact check app.flow:build_flow \
  --scenarios app.scenarios \
  --evals evals/qa.json \
  --overall 0.8
```

It runs contracts, scenarios and dataset evals in one gate and exits non-zero
when any stage fails. The same loop is available as code (`flow.validate()`,
`ScenarioLab`, `evaluate`) — the CLI is not a separate implementation.

## What makes it different

| LangGraph-style imperative graph / CrewAI / LangChain | Reactifact |
| --- | --- |
| Imperative nodes/edges + shared state dict | **Typed Flow graph**: typed nodes, typed artifact ports, stages |
| A program follows a graph / plan | Nodes **react** to artifact state changes |
| Messages and dicts | **Typed, versioned artifacts** (`Claim`, `Evidence`, `Answer`) |
| Orchestration is explicit wiring | Dispatch **falls out of the state**, with explicit stages/cases |
| A unit of work returns a change object | A node **returns typed artifacts**; the runtime compiles them into one atomic patch |
| Flat node list / manual phase ordering | **`flow.stage(...)`** — ordered phases with quiescence barriers, reopen and wake modes |
| Retries/rollback are manual | Context is **git-like versioned** (diff, rollback, branch, merge) |
| “Who produced this?” is lost | **Provenance** links every derived artifact to its inputs |
| HITL interrupts need glue | **`Human[T]` / `PendingQuestion`** is resumable state across chat turns |
| The model guesses the numbers | **Calculations are calculated** — the LLM reasons, Python computes |
| Contracts / scenarios / evals are another stack | **Flow contracts, `ScenarioLab`, dataset evals and CI gates** built in |
| Tracing needs a SaaS add-on | **Native trace stores** (SQLite/Postgres + `/traces` dashboard), audit steps, reads/writes, operations, usage/error rollups, artifact history and run comparison |
| Replay is ad hoc | **Deterministic `context_hash` + `replay --verify`** |
| A web framework is the app | **One `Flow`**, then CLI / HTTP / daemon / MCP adapters |
| Pulls in a framework's dependency tree | **3 core deps**: `pydantic`, `httpx`, `python-dotenv` |

Full breakdown, including where Reactifact is *not* the right choice:
[docs/en/comparison.md](docs/en/comparison.md).

## Who this is for

- **Knowledge assistants over mixed sources.** One question spans Confluence, a
  spreadsheet and a web page; the next spans a different subset. You declare
  what artifacts exist and what agents can do with them, and the runtime derives
  the path. Figures are computed, answers cite their sources, and a run replays
  to the same hash.
- **Multi-step agents that don’t fit one graph.** Search, verification,
  calculation, human approval and outbound actions compose by type; the next
  question can take a different subset without rewiring.
- **Teams that need audit and regression gates.** Typed contracts, scenarios,
  dataset evals, provenance and deterministic replay are first-class, not a
  bolt-on.

**Not for a fixed A → B → C script.** There a plain function or LangGraph is
shorter and just as correct.

**Not a connector library or a managed platform.** If you need dozens of
managed SaaS sources, LlamaIndex is the better tool. Reactifact’s `Source` layer
is deliberately small and code-first: filesystem, CSV, embeddings, web, MCP.

## Reference implementations

These are runnable reference apps, not mock demos. Each exercises a different
part of the runtime.

| Example | What it proves |
| --- | --- |
| [`support`](examples/support) | typed refund flow: fan-out/join, deterministic decision, HITL approval, nested knowledge traces |
| [`fintech_audit`](examples/fintech_audit) | computed numbers, provenance, reproducible hash, no API key |
| [`knowledge`](examples/knowledge) | multi-source retrieval, calculation, verification, citations |
| [`knowledge_formats`](examples/knowledge_formats) | XLSX/PPTX/XML, GCS/Azure, job ledger, CLI and `/knowledge` page |
| [`forklab`](examples/forklab) | deterministic branch/merge and explicit conflict handling |
| [`devops`](examples/devops) | HITL tool agents, tool router, trace dashboard |
| [`workspaces`](examples/workspaces) | two LLM domains, one process, one shared trace store, scoped dashboards |
| [`chat_mcp`](examples/chat_mcp) | chat flow + MCP server in one app: shared store, separate `chat`/`mcp` trace dashboards |
| [`repair`](examples/repair) | budget-aware replanning |
| [`approval_gate`](examples/approval_gate.py) | HITL approval in a chat turn |
| [`masking`](examples/masking) | prompt masking: placeholders leave, originals stay |

## Optional knowledge layer

If the agent needs a corpus, `reactifact.knowledge` is a code-first ingestion
layer — `Connector → RawDocument → Document → Chunk → Index` — with incremental
`DocStore` state, BM25 + RRF hybrid retrieval, ACL-aware reconcile, and
`MemoryIndex` / `SqliteIndex` / `QdrantIndex` / `PgVectorIndex` (plus optional
`ChromaIndex`). It reuses the core `EmbeddingProvider`; `IndexSource` /
`IngestStep` are the only bridges into `Source` / `Step`.

```python
from reactifact.knowledge import KnowledgePipeline, SectionsChunker, SqliteIndex

pipeline = KnowledgePipeline(connector, chunker=SectionsChunker(), index=SqliteIndex(".reactifact/kb.db"))
await pipeline.run(incremental=True)
hits = await pipeline.query("how do I install it?", top_k=5, hybrid=True)
```

Build it into an app: run ingestion from a worker/CLI, register
`IndexSource` for agents, and mount `/knowledge` for operators. See
[Putting it in an app](docs/en/knowledge.md#putting-it-in-an-app); a runnable
offline version is [`examples/knowledge_formats`](examples/knowledge_formats).

Formats: Markdown, HTML, CSV, JSON, PDF, DOCX, XLSX, PPTX and XML. Stores:
filesystem, HTTP, S3, GCS, Azure, GitLab and Confluence (optional extras for
cloud/office formats). Runs are claimed in a
job ledger, and `reactifact knowledge sync|jobs` plus the `/knowledge` page cover
scheduling and ops. See
[Knowledge base](docs/en/knowledge.md) (or [по-русски](docs/ru/knowledge.md)).

## In the box

- **Typed contracts** — `Flow`, typed ports, `any_of`/`join` and correlated
  fan-in; node cases handle mutually exclusive branches, and `validate_contracts`
  catches missing producers before a run.
- **Atomic state** — `Context` with git-like commits, `diff`, `rollback`,
  `branch`, three-way `merge`; artifacts are versioned by content hash.
- **Provenance** — `Answer —supported_by→ Claim —derived_from→ Evidence —
  extracted_from→ Doc`; walk it with `context.related(...)`.
- **HITL and outbox** — `Ask(...)` → `PendingQuestion`; `Act(...)`
  → `PendingAction`, delivered once after commit by the app runtime (`app.runtime(ctx, dispatcher=...)`).
- **Traces and replay** — SQLite/Postgres trace stores with usage/error rollups,
  a compact filterable `/traces` dashboard, HITL inbox, artifact history, run
  comparison, bulk review/export, portable Markdown/HTML/JSON reports,
  `ReplayLLM` and deterministic `context_hash`.
- **Tool-loop context controls** — `run_tool_loop` with compact model-facing
  `ToolOutput` (`llm_text`/`llm_data`/`compact_for_model`), per-tool caps,
  observation folding, deferred tool groups, visibility and concurrency
  metadata.
- **Scenarios and evals** — seeded scenarios, tool/resource faults, record/replay,
  assertions, golden runs, dataset metrics, judges and CI gates.
- **Budgets and lifecycle** — hard `max_seconds` deadlines, stop at a generation
  boundary, readiness via `active_runs()` / `in_flight`.
- **Model-agnostic LLM layer** — one `LLMProvider`; OpenAI, Anthropic, Gemini,
  OpenRouter, Groq, Mistral, DeepSeek, Ollama and more, with caching/failover
  wrappers.
- **Sessions and chat** — `Chat` with `SessionStore`, SSE,
  history, memory policies, per-turn resources and `Chat.http()`.
- **Transports** — CLI, FastAPI (`/docs`, `/contracts`, `/traces`), daemon,
  MCP both ways (`create_mcp_server`, `mcp_stdio_tools`, `mcp_http_tools`).
- **Agent Skills** — bundled instructions for Claude Code, Cursor, Codex,
  Copilot: `reactifact`, `reactifact-agents`, `reactifact-llm`,
  `reactifact-rag`, `reactifact-knowledge`, `reactifact-testing`,
  `reactifact-eval`, `reactifact-observability`,
  `reactifact-from-langchain`, `reactifact-from-crewai`.

## Start here

**Minimal agent, no web**

```bash
uvx reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:pipeline "hello"
uv run reactifact trace
```

**Production HTTP shell**

```bash
uvx reactifact new app my-app
cd my-app && uv sync
cp .env.example .env
uv run reactifact dev
```

**Existing project**

```bash
pip install reactifact             # or: uv add reactifact
reactifact skills install          # teach your coding agent the model
```

Then read [Quickstart](docs/en/quickstart.md) or [Concepts](docs/en/concepts.md).

Upgrading from 0.39? Read the [0.40 migration guide](docs/en/migration-0.40.md)
(removed compatibility aliases and the legacy authoring vocabulary).

## Examples (in-repo, not shipped)

- `starter_app` — copy-pasteable FastAPI app: `llm_step`, explicit RAG, tools, session chat (typed `Flow`/`Application`, no facade).
- `crew` — CrewAI-style support crew ported to typed artifacts, deterministic policy and optional LLM phrasing.
- `knowledge` — multi-source chat: search → evidence → claim verification → answer, with CSV calculation.
- `knowledge_base` — real ingestion: connector → chunks → SQLite/Qdrant, incremental state, hybrid query.
- `knowledge_formats` — mixed formats (XLSX/PPTX/XML), GCS/Azure stores, job ledger, CLI and `/knowledge` page.
- `medic_lab` — hypothesis laboratory: competing hypotheses scored, HITL steering, honest report.
- `devops` — HITL tool agents + LLM tool router + trace dashboard.
- `workspaces` — two LLM domains (`research`, `ops`) in one process, one shared trace store, scoped dashboards + optional admin.
- `support` — typed refund flow: fan-out/join, deterministic decision, HITL approval, nested knowledge traces (CLI + web console).
- `code_review` — deterministic-first diff review: rules + optional LLM findings → linked report.
- `repair` — budget-aware replanning (chat/data in Russian by design).
- `chat` — minimal offline single-model multi-turn conversation.
- `forklab` — deterministic branch & merge.
- `fintech_audit` — auditable, reproducible CSV answer with content hashes and provenance.
- `approval_gate` — HITL approval in one chat: ask, interpret free text, deploy only on `ApprovalDecision.allows()`.
- `masking` — prompt masking: the vendor sees placeholders, the artifact keeps originals.

## Documentation

- [English](docs/en/index.md) · [Русский](docs/ru/index.md) — concepts, sources,
  providers, recipes, patterns, observability, eval, branching, replay, viz/CLI, API.
- [Quickstart](docs/en/quickstart.md) — demo, CLI, HTTP, daemon and MCP in a few lines.
- [Migrating](docs/en/migrating.md) — from LangGraph / CrewAI / LlamaIndex /
  plain Python: concept map, port-one-node, interop, checklist.
- [Why Reactifact](docs/en/why-reactifact.md) — why the graph is derived rather
  than drawn, why determinism, why provenance.
- [Comparison](docs/en/comparison.md) — Reactifact vs LangGraph/CrewAI, feature
  by feature, and when *not* to use Reactifact.
- [docs/decisions/README.md](docs/decisions/README.md) — accepted architecture
  decisions and the rationale behind the current model.
- [docs/constitution.md](docs/constitution.md) — current architecture, design
  rules and implementation status.
- [Roadmap](docs/roadmap.md) — what’s next, and what’s deliberately out of scope.

## Development

```bash
uv sync --extra web
.venv/bin/python -m pytest
.venv/bin/mypy
.venv/bin/ruff check
npx --yes pyright
```

## Status & contributing

Active, pre-1.0 — the API is stabilizing and `1.0` will freeze it (see the
[roadmap](docs/roadmap.md)); releases follow [Keep a Changelog](CHANGELOG.md).
Questions and design discussion live in
[GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions); a star,
or a `good first issue`, helps more than you’d think.

## License

MIT — see [LICENSE](LICENSE).
