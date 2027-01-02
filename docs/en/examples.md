# Examples

Twenty-three runnable examples ship in `examples/` (in-repo, not packaged). Most
are full applications; `tour` isolates the primitives. They are the reference
implementations for the [recipes](recipes.md),
[patterns](patterns.md) and the [port matrix](port-matrix.md) — canonical
examples expose one public `agents/` package per app (one agent per
capability) plus thin `web.py`/`chat.py`/`main.py` entries; the shared chat assembly lives in `assistant.py`; multi-step agents
keep their private stages next to the agent.

All demos run **with or without API keys**: configure `.env` (copy
`.env.example`) for LLM/embedder/image providers, or let them fall back to
deterministic demo mode.

The session-chat demos (`knowledge`, `devops`, `repair`) build their web layer
on the canonical `reactifact.chat` + `reactifact.web` contract — each supplies
only the domain hooks (agents, input model, terminal reply), and the SSE
transport and session persistence come from the framework.

## What each example teaches

| Example | What it teaches | Shape |
| --- | --- | --- |
| `starter_app` | minimal FastAPI app over typed pipelines: `llm_step`, explicit RAG, tools, chat | on-ramp; no auth/settings |
| `crew` | CrewAI-style support crew ported to typed reactive steps (deterministic policy + optional LLM) | migration reference |
| `knowledge` | multi-source RAG, evidence and deterministic CSV calculation | domain web app |
| `knowledge_base` | connector → chunks → index, incremental state, hybrid query | ingestion/CLI |
| `knowledge_formats` | XLSX/PPTX/XML extraction, GCS/Azure stores, job ledger, `knowledge sync` / `jobs`, `/knowledge` page | ingestion/CLI + small web |
| `medic_lab` | competing hypotheses, scoring, HITL steering | domain service |
| `devops` | HITL tools with declarative `DefaultToolPolicy`, authz, per-user memory, traces | closest to production; demo auth |
| `support` | typed refund flow: fan-out/join, deterministic decision, business-keyed idempotency (SQLite or opt-in `PostgresEffectLedger`), decision-bound HITL approval, pre-committed expectations, audit receipt, nested knowledge traces, plus a focused quarantine review scenario | CLI + small web console |
| `workspaces` | two LLM domains, one process, one shared trace store, scoped dashboards + admin | composition reference |
| `code_review` | deterministic diff rules + optional LLM, linked report | CLI/worker |
| `repair` | stage-driven replanning, budget, HITL | domain web app |
| `chat` | minimal transcript + bounded `ChatMemory` | offline chat |
| `chat_mcp` | chat flow + MCP server in one FastAPI app: one `TraceStore`, separate `chat`/`mcp` scopes and dashboards, typed `McpToolCall` columns | composition reference |
| `forklab` | `branch`/`merge`, conflicts and policies | CLI/state exploration |
| `fintech_audit` | computed, reproducible answer with context hash | CLI/auditable pipeline |
| `outbox` | committed side effects, retry and replay; optional `LedgerOutboxDispatcher` + `EffectLedger` business-key demo | worker/daemon pattern |
| `repo_agent` | destructive tool behind approval | CLI/guardrail |
| `masking` | prompt masking: placeholders leave, originals come back | CLI demo |
| `tool_loop_policy` | domain `ToolLoop` subclass: guard, summaries, streamed events | offline CLI |
| `tour` | framework primitives in small scenes | learning |
| `article_047` | 0.47 article companion: `flow.chain` / `flow.fanout` / `flow.join` and quarantine queue/disposition | offline CLI |
| `reliability_proof` | offline proofs: provenance + deterministic replay, outbox redelivery skips a settled effect, trace → redacted regression scenario | offline CLI |
| `fork_and_diff` | checkpoint → two forks with different style → structural diff; shared draft prefix is not re-run | offline CLI |

Use this table to pick the example closest to your problem. If you read only
three, start with `starter_app` (smallest web), `devops` (tools/authz/memory)
and `fintech_audit` (computed, reproducible answer). Examples stay deliberately
focused; they do **not** all carry auth/settings. The production-shaped scaffold
is `reactifact new app|daemon`, not another example.

## `starter_app` — a copy-pasteable web app over typed pipelines

**What it shows:** one FastAPI process you can clone and run, covering the
shapes most apps start with — a structured call (`recipes.llm_step`), RAG built
from explicit `add_search_sources`/`add_materialize_doc` steps with `supported_by`
provenance, an LLM with tools (`create_tool_agent`), and a session-persisted chat
(`Chat`) — plus a trace dashboard for all of them. It uses no separate facade:
every endpoint runs an `Application` over a typed `Flow` graph. The provider is chosen by `from_env()`: no key →
offline/deterministic fallbacks (RAG still answers from `knowledge/` with
citations); `OPENROUTER_API_KEY` → OpenRouter; `OPENAI_BASE_URL` → any
OpenAI-compatible endpoint. Copy the directory and swap the domain.

```bash
uv sync --extra web
uv run python -m examples.starter_app.app      # http://127.0.0.1:8000
```

## `knowledge` — multi-source chat with evidence

**What it shows:** `add_search_sources` over a `reactifact.knowledge` index + a
structured CSV source → lazy `add_materialize_doc` → evidence extraction → claim
verification → answer with provenance; deterministic CSV calculation
(`Spreadsheet` → `Calculation`). The web app also mounts `/traces` (agent runs
with Question/Answer columns), `/contracts` (static consumes/produces/tools) and
`/knowledge/` (ingestion status).

```bash
uv run python ./examples/knowledge/web.py    # FastAPI/SSE + trace dashboard
uv run python ./examples/knowledge/chat.py   # interactive CLI
uv run python -m examples.knowledge.eval    # offline retrieval metrics
```

![CLI demo: asking "how much does gpu cost in total?" — search, compute, verify, and answer with sources.](../img/knowledge-cli-demo.gif)

Key files: `agents/` (planner, search, evidence, calculate, evaluate + the shared `FLOW`), `assistant.py` (`FLOW.compile()` → `app.chat()`), `web.py`.

## `knowledge_base` — code-first ingestion and retrieval

**What it shows:** the optional `reactifact.knowledge` layer over a real corpus:
`Connector -> RawDocument -> Document -> Chunk -> EmbeddingProvider -> Index`,
incremental `DocStore` state, and hybrid (BM25 + RRF) retrieval. Defaults to
SQLite and a deterministic embedder, so it runs offline; `--qdrant-url` switches
the index without changing the pipeline.

```bash
uv run python examples/knowledge_base/build.py --docs docs/en --query "sources"
uv run python examples/knowledge_base/build.py --docs docs/en --store sqlite
uv run python examples/knowledge_base/build.py --docs docs/en --qdrant-url http://localhost:6333
```

Key files: `build.py` (connector, pipeline wiring, query). See
[Knowledge base](knowledge.md).

## `knowledge_formats` — mixed formats, stores and the job ledger

**What it shows:** the 0.38 ingestion path end to end on one generated corpus:
Markdown, CSV, XLSX, PPTX and XML through `AutoExtractor`; a binary-aware
`ListingConnector`; GCS/Azure connector wiring behind the same registry; a
`SqliteJobLedger` shared by `reactifact knowledge sync|jobs` and the
`/knowledge` page; incremental state; and offloaded parsing. Everything runs
offline with a deterministic embedder.

```bash
uv run python -m examples.knowledge_formats          # ingest + query
uv run python -m examples.knowledge_formats extract  # CCT, format by format
uv run python -m examples.knowledge_formats jobs     # ledger history
uv run python -m examples.knowledge_formats serve    # http://127.0.0.1:8000/knowledge/
```

The framework CLI uses the same registry:

```bash
uv run reactifact knowledge sync examples.knowledge_formats.pipeline:REGISTRY \
  --source corpus --state .reactifact/knowledge_formats/state.json \
  --jobs-db .reactifact/knowledge_formats/jobs.sqlite3
```

Key files: `connector.py` (bytes + content types), `pipeline.py` (`REGISTRY`,
paths, `run_ingest`), `main.py`, `web.py`. See
[Knowledge base](knowledge.md) and the
[example README](https://github.com/bzdvdn/reactifact/tree/master/examples/knowledge_formats).

## `medic_lab` — hypothesis laboratory

**What it shows:** one question spawns competing hypotheses; each is
investigated over an evidence pool; **scored** by support/contradiction counts
(scores are calculated, not guessed); HITL steering via `PendingQuestion`;
honest report when evidence is insufficient; `concurrency_limit` (LLM agents = 2,
global cap = 6).

```bash
uv run python ./examples/medic_lab/main.py    # serves uvicorn automatically
```

## `devops` — HITL tool agent (ops assistant)

**What it shows:** `create_tool_agent(..., hitl=True)` + LLM **tool router** (routing is a separate
structured step, `StructuredLLM`), HITL-approved mutations for Kubernetes,
GitLab, Ansible (each is a fateful operation the LLM cannot dream up on its
own); trace dashboard with the `create_trace_router` UI and a `/contracts`
page. It also carries the
trust & safety layer: `guardrails.py` defines a **custom** guardrail (a
destructive production change must cite a `CHG-` ticket) plus secret
redaction, wired onto `RuntimeResources` in one line — the ops policy blocks
injection and unapproved prod changes, redacts PII/secrets, and screens the
raw input too. And it scores its own traffic: `online_eval.py` samples served
runs from the trace store (`trace_source`, custom `routed`/`routed_to`
evaluators), tags passes `eval` / failures `eval:failed`, and `web.py` mounts
`create_online_eval_router` (`POST /api/evals/run`). Two demo identities show
the multi-user layer: `admin1` (admin) and `admin2` (analyst), picked in the UI
and sent as `X-User` (demo authentication only). Each runs with a
`Principal` + `PermissionPolicy` (`policy.py`), so `admin2` can chat, use k8s and
GitLab but is refused before the Ansible agent starts. Long-term memory is
per-user (`MemoryStore(namespace="user:<name>")`): a report summary is recorded
as an outbox `PendingAction` (`remember_later`) and indexed after the
report commits (`MemoryStore.dispatch`), so a failed turn cannot leave a
dangling entry; recall is folded into routing in later sessions, never copied
from the chat history, and never visible in the other user's namespace. Run
the standalone demos (no LLM, no network):

```bash
uv run python ./examples/devops/web.py      # SSE UI + trace dashboard
uv run python ./examples/devops/safety.py   # custom guardrails, end to end
uv run python ./examples/devops/online_eval.py   # online-eval over served runs
uv run python ./examples/devops/catalog.py        # ToolCatalog walkthrough (offline)
```

The k8s destructive `kubectl_restart` approval is a typed
`RestartApproval` form (`approval_schema=` on `create_tool_agent`): the web UI
renders its fields from `resolution_schema` and submits the validated object to
`POST /api/chat/answer` (see [Chat](chat.md#human-in-the-loop-turns)). The
specialists also pass `tool_policy=DefaultToolPolicy()`, so their HITL gate is
the declarative `ToolPolicy` bridge shown in [Recipes](recipes.md).

## `workspaces` — two LLM domains with one trace store

**What it shows:** `create_workspace_app` mounting two independent
`Application`s under URL prefixes, both recording into one `TraceStore` (or
`PostgresStore`), with each trace dashboard scoped by `workspace_id`:

```text
/research/...          a small LLM chat (one typed step)
/ops/...               the full devops HITL/tool assistant
/research/traces       scope="research" only
/ops/traces            scope="ops" only
/admin/traces          all scopes, opt-in Basic auth
```

`examples/workspaces/web.py` is the composition; `examples/workspaces/research.py`
is the minimal domain; `examples/devops` supplies the ops domain. The same
`TraceStore` is passed to `create_workspace_app(traces=...)`, which owns it and
closes it once at shutdown. Set `TRACES_DSN` to switch the shared sink to
Postgres without changing any domain code.

```bash
uv run python -m examples.workspaces.web    # http://127.0.0.1:8000
```

## `code_review` — deterministic-first review agent

**What it shows:** a unified diff → `ChangedFile` → per-file `FileReview`
(deterministic rules plus an optional LLM) → `ReviewReport` with Markdown
findings. Rules catch `eval`/`exec`, `shell=True`, hardcoded secrets, bare
`except`, `TODO` and debug `print`; the report links back to every reviewed
file (`reviewed` relation). Runs offline with no API key.

```bash
python -m examples.code_review.main --demo
git diff | python -m examples.code_review.main
```

## `repair` — budget-aware replanning (Russian by design)

**What it shows:** chat and catalog data are intentionally **Russian** — the
contrast with other English examples is deliberate (localization is a product
concern, not a framework one). The flow: fact collection → LLM design options →
3 photo previews → plan → **deterministic catalog estimate** → HITL approval →
budget complaint triggers a rebuild from an earlier stage with a `_downstream_resets`
rollback. Everything explicit is deterministic; only genuinely generative steps
use the LLM.

The web app mounts `/traces` and `/contracts` next to the chat.

```bash
uv run python ./examples/repair/web.py
uv run python ./examples/repair/chat.py
```

## `chat` — minimal single-model multi-turn conversation (offline)

**What it shows:** the simple multi-turn shape in ~80 lines — one message model
(`ConversationMessage`) both sides write. `Conversation` records turns
(`create_turn`) and renders the thread (`transcript`/`state`); `ChatMemory` with
`keep=` bounds it (`add_window_pruner`) — wired through `Chat`. No LLM, no
API key (a deterministic echo agent answers). The heterogeneous shape (separate
question/answer types) is in the `repair`/`devops`/`knowledge` examples, via
`Transcript`/`MessageSpec` — see [Multi-turn & chat](chat.md).

```bash
.venv/bin/python -m examples.chat.main
```

## `chat_mcp` — chat and MCP in one app, separate trace dashboards

**What it shows:** a FastAPI process that serves a typed chat flow
(`POST /api/chat` and the canonical `/api/chat/stream`) and an MCP server at
`/mcp` at the same time. Both write to the **same** `TraceStore` through one
`Tracer`, but with different scopes: `chat` via `RunConfig(workspace_id="chat")`
and `mcp` via `MCPTraceContext(scope="mcp")`. Each surface gets its own
dashboard:

- `/dashboards/chat/traces` — `Question`/`Reply` columns from the chat
  artifacts;
- `/dashboards/mcp/traces` — `mcp_columns()` (`McpToolCall` → `MCP tool`),
  one standalone trace per `tools/call` with arguments, redacted result preview
  and error classification.

The dashboards share the store and origin, while `dashboard_id=` namespaces
their browser column/view preferences. No LLM or API key is needed; the tools
and chat node search a small in-memory catalog. The MCP streamable-HTTP session
manager's lifespan is entered from the parent FastAPI lifespan.

```bash
.venv/bin/python -m examples.chat_mcp.app
# http://127.0.0.1:8000/dashboards/chat/traces
# http://127.0.0.1:8000/dashboards/mcp/traces
```

See [`examples/chat_mcp/README.md`](https://github.com/bzdvdn/reactifact/blob/master/examples/chat_mcp/README.md) for a
minimal `mcp_http_client` call and the wiring notes.

## `forklab` — branch & merge (§39-§40)

**What it shows:** deterministic alternative-state exploration — one question,
two research strategies on **their own forks** (`Context.branch()`); a
three-way `merge()` that either unions cleanly or raises an explicit
`MergeConflict` (§40, never a silent choice); an evaluator over the merged
state whose `Answer` is linked `supported_by` to findings from **both**
branches. Fully offline (§67) — the point is the state semantics, not a model.
A `--conflict` flag demonstrates the conflict-and-policy-resolve loop.

```bash
uv run python -m examples.forklab.main            # happy path
uv run python -m examples.forklab.main --mermaid  # merged provenance graph
uv run python -m examples.forklab.main --conflict # explicit MergeConflict + policy
```

![forklab demo: two strategies investigate on separate forks and merge; a conflicting edit raises MergeConflict and re-merges under a policy.](../img/forklab-demo.gif)

The same pattern is the natural base for rewriting `medic_lab`: hypotheses
become real forks instead of tag-routed channels.

## `fintech_audit` — auditable, reproducible answer

**What it shows:** a finance question (*"what is the Q2 cloud spend variance,
and does policy require approval?"*) answered from a transactions CSV, a budget
CSV and a policy document. The audit story, end to end: the figures are computed
in plain Python (the model is never the source of truth, §67); every derived
artifact links to what it came from; `reactifact.audit.build_report` renders the
answer with a content hash per artifact and a `context_sha256` for the run; and
re-running the pipeline hashes identically — the check
`reactifact replay <store> --session <id> --verify <hash>` runs against a saved
session. Offline, no key.

```bash
uv run python -m examples.fintech_audit.main
```

![fintech_audit demo: the variance and its audit report, then the reproducibility check — a second run prints the same context hash.](../img/fintech-audit-demo.gif)

See also [`reactifact/audit.py`](../reference/index.md) (`build_report`,
`context_hash`, `report_to_markdown`) and [Observability](observability.md) for
shipping such a run to a sink with `redactor=`.

## `outbox` — external effects as committed state

**What it shows:** the outbox contract in seven deterministic cases — a step
records `Act(...)` instead of doing I/O; the app runtime (`app.runtime(ctx, dispatcher=...)`) sends
after the commit; re-derivation, same-generation duplicates, merged branches,
replay, failure→retry and an app-owned retry wrapper all keep one delivery.
No LLM, no network; the fake dispatcher makes the count visible.

```bash
uv run python -m examples.outbox.main
uv run python -m examples.outbox.ledger   # LedgerOutboxDispatcher + EffectLedger
```

`examples/outbox/ledger.py` adds the optional business-key companion:
`LedgerOutboxDispatcher(ledger, execute)` reserves the intent, records attempts
(including `unknown` and receipts), leaves failures pending for retry or
explicit reconciliation and skips redelivery after a settled ledger intent
(`PostgresEffectLedger` is a drop-in).

See [Outbox in production](durability.md#outbox-in-production) for the
at-least-once contract and the app-owned drain/retry policy.

## `repo_agent` — a destructive tool behind approval

**What it shows:** a `create_tool_agent(..., hitl=True)` coding assistant over a tiny repository.
`read_file` and `run_tests` run immediately; `git_commit` is
`@tool(destructive=True)`, so the runtime turns the model's decision into a
`PendingQuestion(kind="approve")` and executes only after `context.resume(...)`.
The provider is scripted, so the demo is offline and deterministic.

```bash
uv run python -m examples.repo_agent.main
```

## `masking` — the model analyses data it cannot identify

**What it shows:** an employee directory sent through `MaskingLLM`. Names,
emails, phones and SSNs leave as reversible placeholders
(`[[PERSON:EMP-010]]`), while role, department, project and salary stay
readable — so the model can still answer "who is the highest paid" and "which
department costs the most". The prompt is a normal production prompt (role,
data, questions); the wrapper adds its own placeholder hint. Both a free-text
`Analysis` (`llm.chat`) and a typed `Report` (`llm.structured`, `--json`) are
shown. The reply is restored before the artifact is committed, so the
application never sees a token. Offline, a stand-in model answers from the
masked table; `--live` sends the same request to `from_env()` and enforces the
privacy invariant only.

```bash
uv run python -m examples.masking
uv run python -m examples.masking --json
uv run python -m examples.masking --live   # OPENROUTER_API_KEY / OPENAI_BASE_URL
```

See [Trust & safety](safety.md#prompt-masking).

## `tool_loop_policy` — a domain `ToolLoop` subclass (offline)

**What it shows:** the core `ToolLoop` extended through hooks: `guard_tool`
blocks a destructive tool with an approval reason, `summarize_observation`
folds older observations, `on_event(event)` receives typed lifecycle events
(with round/call ids) and `on_tool_result` reports per-call progress,
`stream=True` consumes native tool-call deltas as typed events, and explicit
`max_tool_calls` bounds execution. The scripted provider runs deterministically
without keys or network; MCP tools from `reactifact.mcp` plug into the same
`tools=` list.

```bash
uv run python -m examples.tool_loop_policy
```

## `tour` — the framework primitives in twenty-two small scenes

**What it shows:** the parts that are easy to miss when reading a full app:
typed artifacts with `version_history` / `diff` / `compact`; typed inputs with
`Latest`, implicit read-only inputs and `Consume(..., debounce=True)`; a SQLite
session that survives a restart, resumes a pending event and replays an earlier
commit;
an optional LLM step; agent retries and per-step deadlines; a schema-backed HITL
question resumed with a Pydantic model; checkpoints/forks; the typed
`Runtime.astream_events` modes; an optimistic-write conflict resolved by a
merge policy; and a subflow on an isolated Context with a parent-run trace link,
plus a MapReduce fan-out/reduce, a peer-to-peer swarm handoff, tool
record/replay via `Runtime.replay_run`, an A/B experiment with a winner,
`ResourceKey` typed DI (`Annotated[T, KEY]`), a static contract validation, namespaced
long-term memory, an offline knowledge pipeline with hybrid retrieval and
metrics, and a tool-catalog scene (metadata, lazy groups, selective
`load_tools`, `search_tools`/`invoke_tool`, per-round `tool_selector` and
target-named trace observations), plus `flow_wiring` (`flow.chain`,
`flow.fanout`, `flow.join`), `quarantine` (explicit marker/queue/disposition)
and `scenario` (`scenario_from_trace` redaction, written types and `verify`).
Every scene is offline by default, and the `model` scene runs with a provider
only when `--llm` is passed.

```bash
uv run python -m examples.tour.main                 # all scenes, offline
uv run python -m examples.tour.main --scene state   # versions + compaction
uv run python -m examples.tour.main --scene durable --db /tmp/tour.sqlite3
uv run python -m examples.tour.main --scene resilience
uv run python -m examples.tour.main --scene hitl
uv run python -m examples.tour.main --scene keyed_resources
uv run python -m examples.tour.main --scene knowledge
uv run python -m examples.tour.main --scene time_travel
uv run python -m examples.tour.main --scene events
uv run python -m examples.tour.main --scene conflicts
uv run python -m examples.tour.main --scene subflow
uv run python -m examples.tour.main --scene map_reduce
uv run python -m examples.tour.main --scene swarm
uv run python -m examples.tour.main --scene replay
uv run python -m examples.tour.main --scene experiment
uv run python -m examples.tour.main --scene validate
uv run python -m examples.tour.main --scene memory
uv run python -m examples.tour.main --scene catalog
uv run python -m examples.tour.main --scene flow_wiring
uv run python -m examples.tour.main --scene quarantine
uv run python -m examples.tour.main --scene scenario
uv run python -m examples.tour.main --llm --scene model
```

With `--llm`, `from_env()` reads `examples/tour/.env` (copy `.env.example`);
without a provider the model scene prints an honest deterministic brief. See
[`examples/tour`](https://github.com/bzdvdn/reactifact/tree/master/examples/tour).

## Running tests

```bash
.venv/bin/python -m pytest      # full suite (PostgreSQL cases skip without TEST_PG_DSN)
.venv/bin/mypy                  # strict typing across the repo
.venv/bin/ruff check            # lint
```

`uv sync` installs the dev+web groups from `pyproject.toml`; `uv build` ships
only the `reactifact` wheel (examples and docs are not packaged).
