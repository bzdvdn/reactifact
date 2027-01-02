---
name: reactifact-observability
description: Observe and persist reactifact runs — traces and TraceStore/PostgresStore, Prometheus metrics, session save/resume and checkpoints, deterministic replay and branching, the graph/trace/context CLI (including trace --wiring/--dsn/--scope), wiring overlays and Mermaid visualization, plus the knowledge ingestion job ledger/`/knowledge` page. Use whenever the user asks to log, trace, monitor, debug, persist, resume, replay, branch, or visualize a reactifact pipeline, to serve a traces/metrics UI or dashboard, or to inspect knowledge ingestion jobs. Not for writing tests (`reactifact-testing`) or quality evals (`reactifact-eval`).
---

# Observability, persistence and replay

Everything a run does is already structured — artifacts, relations, patches,
turns. Observability is a matter of *subscribing* to it: pass sinks to the
`Runtime`, and the same data powers traces, metrics, replay and diagrams. `RunConfig` is
passed to `flow.compile(config=...)`, or to `Application` for legacy pipeline
definitions.

## Traces

Attach a tracer (or several — `tracer=[a, b]` composes `Tracer` instances):

```python
# not-run: illustrative
from reactifact import RunConfig
from reactifact.tracing import Tracer, TraceStore

store = TraceStore("traces.db", max_runs=200)
app = flow.compile(config=RunConfig(tracer=Tracer(store=store)))
await app.run_context(ctx)
```

A `RunTrace` holds `outcome`, `duration_ms`, and one `AgentSpan` per agent run
with its `reads`/`writes` (`ArtifactRef`: `data_type`, `op_type`, truncated
`data`), `relations` (`RelationRef`), `llm_calls` (`LLMCall`: provider, model,
tokens, latency, `prompt_hash`, error, and `reasoning` separated from
`response`) and `error`. `store.query(session_id=…, outcome=…, tags=…, q=…)`
reads runs back; `store.tag_runs(...)` / `list_tags(...)` annotate them for
review. Sinks: `OTLPTracer` (OpenTelemetry) and `LangfuseTracer`; `TraceStore`
also has a `PostgresStore` variant.

`reactifact.audit.build_report(context, answer)` returns a portable
`AuditReport` (JSON/Markdown): provenance chain with content hashes,
`context_sha256`, `hash_algorithm`/`hash_canonicalization`/`hash_scope`,
`code_version` (`REACTIFACT_CODE_VERSION`, else `git describe` in a source
checkout, else package version),
`code_version_dirty` (`True`/`False`/`None`; env override or git dirty state), `model_id`, `prompt_version`,
`metadata` and `captures`. Provenance traversal follows core `RelationName`s
plus custom relations registered with `include_in_audit=True`
(`default_relations()`); pass `relations=[...]` to override, and use
`include_in_audit=False` for non-provenance links. `context_hash` covers canonical state (artifact
ids/types/versions/content hashes + relations), not code/model/prompt; record
those version markers alongside the receipt. `canonical-json-v1` is a tagged
canonicalizer; `register_canonicalizer` lets an old receipt be re-derived with
its old tag. `AuditReport.expectation_manifests` /
`expectation_results` show pre-registered artifact expectations and flagged
deviations; `QUARANTINE` failures add `QuarantineMarker` artifacts, waiver
decisions appear as `expectation_waived` / `expectation_waiver_expired` trace
decisions, and `flow.describe()` shows expectation stages/owners/acks (an
expired `warn_until` emits `expectation_stage_promoted` even with zero
violations while the gate stays `error`). Quarantine markers awaiting review
are listed by `quarantine_queue(context)`; explicit
`record_quarantine_disposition` writes `acknowledged`/`compensated`/`released`/
`expired` resolutions, and `prune_quarantine(..., policy=QuarantineRetentionPolicy(
max_age_days=..., unresolved="refuse"|"expire"))` returns a dry-run/actual
`QuarantinePruneReport` with `as_of`/`cutoff`/refused/selected/digest; payload
erasure leaves a `Tombstone` while markers stay by default. The trace-store
projection feeds the `/hitl` **Quarantine queue** tab
(`/hitl?tab=quarantine`, `GET /api/quarantine`, `POST /api/quarantine/disposition`)
with owner/status/age filters and disposition actions;
`QuarantineMarker.owner` comes from `Expectation.owner`, and
`reactifact quarantine <traces.db>` mirrors the queue for headless CI
(`--fail-on-open`, `--disposition`).
`SourceCapture` artifacts (`add_materialize_doc(..., capture=True)`,
`Source.resolve_captured`, `KnowledgePipeline(capture=True, ...)`) pin raw-source
digest, source revision, extractor identity/config and retrieval params;
`AuditReport.captures` surfaces them, `FileCaptureStore`/`InMemoryCaptureStore`
archive raw bytes, `verify_capture_bytes` checks the digest and
`verify_extraction` returns `match`/`drift`/`unverifiable`. Attestations are
optional records checked by a verifier; built-ins are `HmacAttestationVerifier`
(stdlib HMAC-SHA256 `sign`/`verify` with key ids) and
`HttpAttestationVerifier` (POSTs to an external endpoint expecting
`{"valid": bool}`, fail-closed); custom `AttestationVerifier` callables still
work (`output_sha256` supports byte-identical collision checks).
`duplicate_attestation_keys` and `duplicate_attestation_outputs` plus
`CaptureReceipt` collision fields flag aliasing/identical outputs as signals,
not proof of truth or independence — the framework does not claim either from
inside.

Warehouse/table reads pin a time-slice with `WarehouseSource`/`TableSnapshot`:
`query_sha256` (canonical query + params + extraction contract)`,
`result_sha256` (exact result bytes), `snapshot_id`/`as_of` temporal identity,
environment metadata (engine/schema/collation/timezone/planner) and
`capture_sha256` binding the identity tuple; `CaptureStore` can archive result
bytes. `verify_table_snapshot` reports `match`, `drift`, `unverifiable`,
`same_extraction_newer_engine` or `environment_drift` — matching bytes at a
different snapshot id/as-of is `drift`, never clean; direct DB/tool reads
without capture stay partial. `AuditReport.table_snapshots` renders the pinned
snapshots; `SQLiteWarehouseSource`/`PostgresWarehouseSource` are live
`WarehouseSource` adapters (read-only SQL, engine environment metadata,
Postgres snapshot identity); this protocol is not a `Source` implementation.

PostgreSQL-backed stores (`PostgresStore`, `PostgreSQLKVBackend`,
`PostgresDocumentArchive`, `PostgresJobLedger`, `PostgresEffectLedger`,
`PgVectorIndex`) default to the `reactifact` schema; pass
`schema="public"`/`schema=None` for legacy search_path tables or another
identifier for a custom namespace. If legacy tables exist in the current
schema while `reactifact` is empty, initialization raises an actionable error
instead of silently showing empty data. `PostgresPool` (`reactifact.postgres`)
is the shared async pool: pass `pool=` to `PostgresStore` and
`PostgreSQLKVBackend` to reuse one bounded connection set, check health with
`pool.ping()`/`store.ping()`, and close only the owner (`aclose()`; borrowing
stores leave it open).

## Live updates, compare and grouping

`GET /api/events` is a Server-Sent Events stream of trace-store changes
(`run`/`delete`/`tag`/`quarantine`, monotonic `cursor`, optional
`?scope=&session_id=` filters, `Last-Event-ID` resume); `TraceStore` and
`PostgresStore` expose `subscribe()`/`TraceEventBus` for it. The dashboard
templates subscribe through `assets/live.js` with automatic polling fallback
and patch filters/scroll/drawers instead of reloading.

The traces list has a **Group by** selector (`HITL ladder`/`flat`/`session`/
`branch tree`, URL-stored) with aggregate group headers, and **Compare
selected** (2–8 runs) opens `/traces/compare` backed by
`GET /api/traces/compare?ids=…&baseline=…` (`diff_traces_many`): metrics matrix
with deltas, agent rollups, pairwise artifact/content and LLM-response diffs,
baseline selector and a **first divergence** pointer. The run page keeps
Tree/Waterfall + search/quick-filter in the URL, offers **compare previous run
in session**, **scenario** export (`GET /api/traces/{id}/scenario`), and
live-refreshes preserving scroll/open details; the list shows a new-updates
banner instead of jumping when paging/selecting. Waterfall controls jump to
first error / slowest span / critical path and zoom.
Contracts `/contracts` persists `?q=`/`?view=` + anchors, has Snapshot /
Diff snapshot modal (`GET /api/contracts/snapshot`, `POST /api/contracts/diff`),
Expectations filters/sorting/review controls, and `traces?agent=…` links only
when cross-links are enabled.
When mounting several surfaces in a custom FastAPI app, use
`create_observability_router(traces=..., contracts=..., metrics=...,
online_eval=..., knowledge=..., prefix=..., dependencies=...)` (or
`mount_observability(app, ...)`): it enables trace↔contracts links only when
both are present, shares auth/prefix and avoids hand-wiring routers. Standalone
`create_trace_router`/`create_contracts_router` emit no cross-links by default
(opt in via `contracts_url=`/`traces_url=`).

## Trace table columns

`create_trace_router(store, columns=[...])` adds artifact/timeline-derived columns
to the `/traces` table (and the run page Fields card). Columns are computed
server-side per run into `fields`; `get_many`-style bulk reads keep list queries
from becoming N+1.

```python
# not-run: illustrative
from reactifact.tracing import TraceColumn, chat_columns

columns = [
    TraceColumn(
        label="Question",
        agent="route",
        type=UserMsg,
        field="text",
        direction="read",
        event_artifact=True,
        scope="related_run",
        follow="resumed_question",
    ),
    TraceColumn(
        label="Pending",
        type="PendingQuestion",
        field="question",
        direction="write",
        op_types=("create", "update"),
    ),
    *chat_columns(only=("user_message", "assistant_message", "hitl_answer")),
]
# router = create_trace_router(store, columns=columns)
```

- `agents=("route", "reply")` / `exclude_agents=("memory",)` (plus legacy
  `agent=`) filter spans; `event_artifact=True` keeps only the artifact that
  triggered the span (`span.event_artifact_id`), excluding historical reads.
- `op_types=("create", "update")` filters operations; `delete` tombstones and
  empty write payloads are ignored by default so they cannot erase a column.
- `scope="run"` looks at the row run; `scope="session"` resolves as of that run
  (chronological prefix); `scope="related_run"` follows HITL links:
  `follow="resumed_question"` goes answer → ask, `follow="answered_question"`
  goes ask → answer (for example a `User reply` column from
  `PendingQuestion.resolution`). It falls back to the row's own run if no
  related run exists.
- `chat_columns()` builds timeline-backed chat presets from
  `build_session_timeline`: `user_message`, `assistant_message`,
  `hitl_question`, `hitl_answer`; pass `only=` and `labels=` to select/rename.
- `mcp_columns()` (from `reactifact.mcp`) builds the default `MCP tool` column
  for server-side MCP traces (`McpToolCall` write artifact, agent `mcp`).
  Multiple trace dashboards can share one store: give each router a distinct
  prefix, `scope`, `columns` and `dashboard_id=` so browser column/views
  preferences stay separate.
- `/api/columns` lists labels; `/api/traces` items carry `fields`. Columns honor
  `TraceLimits(max_data_chars=…)`; missing/unparseable values use `default`
  (usually `—`). Copy configs live in `examples/devops/web.py` and
  `examples/repair/web.py`.

## Trace UI/API refreshers

- `/api/traces` returns rollups (`llm_calls`, `tool_calls`, `error_count`,
  `max_span_ms`) and accepts `agent`, `has_errors`, duration/token bounds, and
  `sort=tokens|errors|llm_calls|tool_calls|max_span_ms`.
- `/api/traces/{id}/compare?with={other}` diffs two runs; the run page has
  **Compare** and **Artifacts** cards (artifact history is
  `/api/artifacts/{id}/runs`).
- Bulk ops: `POST /api/traces/delete` `{run_ids}`; export selected with
  `/api/traces/export?ids=...&format=jsonl`.
- `/api/sessions/{id}/timeline?include_artifacts=false&include_spans=false` keeps
  large session payloads light; `/api/hitl` filters by `agent`,
  `requested_by`, `answered_by`, `min_wait_ms`.
- UI: Artifacts card is collapsed by default and its history opens in a wide
  modal; Compare is on the run page; empty workspace/tags columns hide and
  extra columns truncate so the traces table remains responsive.

## Why didn't it run?

`RunTrace.decisions` explains skipped work without turning every non-match into
a span: `skipped_guard` (code/phase), `skipped_gate` (event mismatch/missing
input/stale event), `skipped_missing_input` (parameter and expected types),
`event_unmatched`, `stage_enter`/`stage_settled`, `fallback` and non-completed
`outcome`, plus `tool_policy` for `ToolLoop(tool_policy=...)` decisions
(action/code/tool/call_id/round). `TraceLimits(max_decisions=...)` bounds the
list.

```bash
reactifact trace traces.db <run_id> --why
reactifact trace traces.db <run_id> --why --filter evidence
reactifact trace --dsn postgresql://... <run_id> --why
reactifact trace traces.db <run_id> --wiring app.pipeline:build_pipeline
```

The same list is on the trace detail page and in `RunTrace.decisions`; decision
text goes through `RuntimeResources.redactor`. A run that carried an
`Invocation` also stores `invocation_id`, `invocation_scope` and
`idempotency_key`, so a trace can be matched to its idempotency record.

`trace --wiring MODULE` overlays the run on the declared wiring: which steps
ran, their trigger, actual writes, missing declared outputs and skip reasons
(`overlay(trace)` in Python). `--dsn` switches to `PostgresStore`; `--scope`
picks the latest run in a workspace.

## Contracts page

`create_contracts_router(agents)` (`reactifact.contracts.web`) serves the
declared surface as `/contracts` (HTML), `/api/contracts` (JSON) and
`/contracts.md`; it is opt-in and supports Basic auth. The page shows the
wiring table, artifact inventory, artifact-first flow, group graph and
collapsed contract tree; when the report has expectations it also renders an
**Expectations** dashboard section: manifest hash, waiver policy, effective
stages/owners/deadlines, waivers (actor/reason/expiry/self-renewal streaks) and
stage acknowledgments with a shared `total/active/expired/indefinite/active_expiring`
summary. Contracts payloads are schema v2 with a required `review_view`; pass
`?as_of=...&review_within=7d` (or CLI `--as-of`/`--review-within`) for a
read-only historical view with `expiring_soon`; legacy payloads read as
`unknown` via `review_view_from_payload(...)`. `flow.wiring()` /
`flow.describe()` keep the seed/answer schemas and validated wiring. CLI:
`reactifact contracts <module|module:factory> --format table`, `--snapshot PATH`,
`--diff PATH --fail-on-drift`.

## Knowledge ingestion jobs

Corpus builds are background jobs, not agent runs, so they do **not** go into
`RunTrace`. `reactifact.knowledge` keeps its own `DocStore` run history and a
`JobLedger` (`SqliteJobLedger` by default, `PostgresJobLedger` for a fleet):

```python
# not-run: illustrative
from fastapi import FastAPI
from reactifact.knowledge.web import create_knowledge_router

app = FastAPI()
app.include_router(
    create_knowledge_router(docstore, index=pipeline.index, ledger=ledger),
    prefix="/knowledge",
)
```

The page shows jobs (status, attempt, duration, docs/chunks, error, cancel) and
per-source run history. `application.http(knowledge=(docstore, index, ledger))`
mounts it in one line. CLI: `reactifact knowledge sync|jobs --jobs-db ...`;
`failure_kind(exc)` tells a queue whether a failed ingest is transient or
permanent. `/knowledge` is independent of `/traces`: agent runs and corpus
builds have different lifecycles. See `docs/en/knowledge.md` and
`examples/knowledge_formats`.

## Metrics

`Metrics` is a dependency-free in-process collector; `MetricsTracer` fills it
from the same tracing hook, so one `Runtime` gives both traces and metrics:

```python
from pydantic import BaseModel
from reactifact import Context, Flow, RunConfig, RuntimeResources
from reactifact.metrics import Metrics, MetricsTracer


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text)


flow = Flow("answerer")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer_agent")
flow.output(out)

metrics = Metrics()
app = flow.compile(
    config=RunConfig(tracer=MetricsTracer(metrics)),
    validate=False,
)
ctx = Context(resources=RuntimeResources(metrics=metrics))
ctx.create(Question(text="hi"))
app.run_context(ctx)

assert 'reactifact_runs_total{outcome="completed"} 1' in metrics.render()
```

Counters cover run/budget outcomes, agent runs, LLM calls/tokens/errors/cost
(with a `pricer`), and artifact/relation counts; histograms cover agent and LLM
latency. `metrics.render()` is the Prometheus text exposition (no
`prometheus_client`); `create_metrics_router(metrics)` serves `GET /metrics`
(the `web` extra). For app-specific signals, `RuntimeResources(metrics=...)`
exposes the same sink to steps (`context.resources.metrics.increment(
"route_total", route=...)`) — it is a no-op until configured.

## Sessions and durability

A `Session` binds a `Context` to a key-value store so a restart resumes from the
last commit:

```python
# not-run: illustrative
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend

store = SessionStore(FileKVBackend("./sessions"))
app = flow.compile()
session = await store.open("user-42", resources=resources)
await app.runtime(session.context, session=session).arun()
# saves per commit (session_save_policy="per_commit")
# later, in a new process:
session = await store.open("user-42", resources=resources)
assert session.loaded
```

Session KV backends: `InMemoryKVBackend`, `FileKVBackend`, `SQLiteKVBackend`,
`PostgreSQLKVBackend` (the `pg` extra, an `AppendBackend`). PostgreSQL-backed
stores use the `reactifact` schema by default (`schema=` overrides;
`schema=None` keeps legacy search_path tables; legacy data in the current
schema raises an actionable error instead of silently hiding it). Checkpoint backends
(`FileBackend`, `SQLiteBackend`) snapshot the working tree/commit chain for
branching and time travel.

## Replay and branching

- `ReplayLLM(recording, mode="record"|"replay")` records every LLM call and
  replays it without the network, raising `ReplayMiss` on divergence.
  `replay_summary(context)` reports what a run would replay.
- `python -m reactifact replay <sessions.sqlite3>` does a deterministic state
  replay of a saved session. It never re-runs the runtime, so recorded outbound
  side effects (`PendingAction`, dispatched by `Runtime(dispatcher=...)`) are
  read back — never re-sent; the summary prints
  `dispatched / pending / failed / unknown`
  action counts.
- Branching forks a session's state (`BranchStore` over a KV backend);
  `python -m reactifact branch <path> <session> <action>` manages forks.
- After an ambiguous join, `record_replay_provenance(context, drift)` writes a
  `ReplayRecord`; `AuditReport.replays` (JSON/Markdown) shows `mode=replay`
  vs `mode=fresh_after_drift`, plus actor/reason and expected/actual hashes.

## Correlated logging

`configure_logging()` (from `reactifact`) turns on structured logs under
`reactifact.*` — silent until called; `json=True` for one object per line.
Every line carries `run_id`/`session_id`/`generation`/`agent`/`request_id`;
add app fields with `bind(...)` and `get_logger(__name__)`. Logs are metadata
(no artifact/prompt content).

```python
from reactifact import bind, configure_logging, get_logger

configure_logging(level="INFO")
log = get_logger(__name__)
with bind(tenant="acme"):
    log.info("handling request")
```

## CLI and visualization

```bash
reactifact graph  examples.knowledge.agents     # static agent blueprint
reactifact trace                                 # latest .reactifact/traces.db
reactifact trace  traces.db                     # run diagram (Mermaid)
reactifact context sessions.sqlite3             # live provenance graph
reactifact replay  sessions.sqlite3             # deterministic replay
reactifact branch  sessions.sqlite3 <session> list
reactifact skills  install                      # bundled agent skills
reactifact dev                                  # app + /contracts + /traces URLs
reactifact check my_app.pipeline:pipeline --evals evals/qa.json --overall 0.8
```

Everything prints Mermaid — paste it into GitHub, Notion or mermaid.live. In
code, `reactifact.viz.blueprint(agents)`, `trace_to_mermaid(trace)` and
`context_to_mermaid(context)` produce the same diagrams.

## Where to look

- `docs/en/observability.md`, `docs/en/durability.md`, `docs/en/replay.md`,
  `docs/en/viz.md`, `docs/en/knowledge.md`.
- `create_trace_router(store)` from `reactifact.tracing.web` for a traces UI,
  or `reactifact dev` for a local app with `/contracts` and `/traces`.
- `create_knowledge_router(...)` from `reactifact.knowledge.web` for ingestion
  jobs, or `examples/knowledge_formats` for a runnable offline version.
