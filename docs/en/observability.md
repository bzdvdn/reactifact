# Observability

Every run records a trace. Traces are *observable by default*: the demo
dashboards work offline with no external services, and you can additionally ship
traces to Langfuse or Postgres.

## What a trace contains

A `RunTrace` is one run of the runtime (until `astream`/`run` ends):

- **Agent spans** (`AgentSpan`) — what each agent did: artifact reads and
  writes, the key/value summary of the patch it produced, the consumed artifact
  type that triggered it (`event_artifact_type`), which produces actually ran
  (`produces`: name, authored operations, latency), and which tools it executed
  (`tools`: `ToolRun` name/produce/latency/status/chars/output — args are
  opt-in, output is truncated/redacted by the trace policy).
  The dashboard, OTLP (`reactifact.tracing`) and Langfuse
  (`langfuse.observation.metadata.tools`) carry the same list; Langfuse/OTLP
  also emit a child span per tool, placed by `ToolRun.started_at` (parallel
  calls overlap). Tool args are omitted by default — set
  `RuntimeResources(record_tool_args=True)` to include them (scrubbed by
  `redactor=`). `Tool.execute` is instrumented on the class, so a direct call
  inside a step lands in the same `tools` list as `execute_tool`.
- **Agent contract** (`AgentContract`) — the declared `consumes`/`produces`/
  `tools`/`priority`, plus the concrete `event_artifact_id`. The Work view
  renders explicit `consumes → produces` lists, mutes declared-but-not-run
  items, and a click on any chip filters the visible spans.
- **LLM calls** (`LLMCall`) — prompts, responses (truncated), token usage,
  latency, the step that made the call (`LLMCall.step`), the tools offered in
  the request (`available_tools`) and the raw `tool_calls` the model returned,
  so "the model did not call the tool" vs "the tool was never passed" is
  visible without re-running; `temperature`/`max_tokens`/`response_format` are
  recorded too; provider reasoning/thinking text is stored separately in
  `LLMCall.reasoning` (redacted and clipped like `response`); the Work view
  nests the call under that step.
- **Knowledge operations** (`OperationRun`) — non-LLM, non-tool work inside a
  step, recorded when a trace is active: embedding calls
  (`OperationKind.EMBEDDING`), index search/upsert/keyword/count
  (`OperationKind.INDEX`), `knowledge.query`/`query_by_vector`
  (`OperationKind.RETRIEVAL`) and sandbox commands (`OperationKind.SANDBOX`).
  `OperationKind` is a `StrEnum` (exported from `reactifact.tracing`); traces
  store plain strings and custom string kinds remain accepted. Attributes carry
  counts, dimensions, cache hits, `top_k`, result counts, `filters`,
  `principals_count`, `min_score`, `max_per_document`, `rerank`/`mmr` flags
  and — for retrieval and keyword search — the query text (redacted and
  clipped); embedding rows also carry the embedder `provider_signature` and
  `model`. Embedding texts and vectors are never recorded. `KnowledgePipeline` and
  `query()` install the wrappers automatically; custom embedders/indexes use
  `instrument_embedder`/`instrument_indexer`. Sync/ingestion outside the
  runtime has no active trace and stays in logs. Operations carry `id`,
  `parent_id` and `depth`, so embeddings and index calls nest under the
  `knowledge.query` that triggered them. Langfuse and OTLP emit a child span
  per operation (with the matching parent span), and their LLM generation
  spans carry
  `available_tools`/`tool_calls`/`parse_mode` plus request parameters.
- **Timing and ordering** — the whole causal chain of a run, in order. Agent
  spans, step runs (`StepRun.started_at`), LLM calls (`LLMCall.started_at`) and tools
  (`ToolRun.started_at`) carry wall-clock starts, so the timeline can place
  parallel work and nested calls without guessing.

A huge run is read in pages: `get(span_limit=…, span_offset=…)` (default 500)
returns `span_total`/`has_more_spans`, the detail UI loads more on demand, and
Mermaid is built only for a capped window. Write-time caps
(`Tracer(limits=TraceLimits(...))`) mark a trace `trace_truncated` instead of
letting it grow without bound. `DELETE /api/traces/{id}` and
`DELETE /api/sessions/{id}` (or `delete_run`/`delete_session`) remove a bad run
or session; the session itself stays visible until you choose to delete it.

`RecordingLLM` wraps your provider for free, so **LLM call tracking needs no
code** — just wire it at resources time.

## Storing and viewing

### SQLite store + web dashboard (local, offline)

```python
from reactifact.tracing import TraceStore

store = TraceStore("traces.db")   # SQLite sink; also serves runs back to the UI
```

The store's interface is async (`export`/`query`/`get`); the SQLite core runs in
a worker thread, so the same object works in a web app and in plain sync code.

The dashboard is a FastAPI router mounted on your app:

```python
from reactifact.tracing.web import create_trace_router

app.include_router(create_trace_router(store), prefix="/traces")
```

It serves a small app shell (shared `templates/app.css`): a collapsible sidebar
(Traces / Sessions), `/traces` (list of runs, filterable), `/traces/{id}` (stat
tiles, spans, reads, writes, LLM input/output, timing, a native **causal
chain** (runtime → agent → step → LLM/tool → commit), a live Mermaid
**evidence graph** — written artifacts with `patch.link` provenance edges,
§34 — and a **Contracts** modal built from each span's recorded
`AgentSpan.contract` (declared consumes/steps/tools plus actual steps, writes
and skipped decisions), `/sessions` and per-session conversation pages
`/sessions/{id}` with a linked run timeline. The
`devops` example mounts this router and is the reference UI.

![Traces list: filterable by outcome and session, each row showing duration and span count.](../img/tracer-list.png)

Opening a run starts with the overview — wall time, work, spans, LLM/tool time,
errors and tokens:

![Run overview: duration, work, spans, LLM/tool time, errors and tokens.](../img/tracer-run-card.png)

The **Work** card has two views. **Tree** groups spans by stage when the flow
declares them, then by node/agent, and shows the declared steps plus what
actually ran: trigger → output artifact chips, reads/writes, steps, LLM/tool
calls and nested knowledge operations. Clicking a chip filters the visible spans:

![Work tree: spans grouped by agent (and stage when declared), showing trigger → output artifact chips, steps and write counts.](../img/tracer-run-detail.png)

**Waterfall** puts `span → step → LLM/tool` on one time axis, so parallel work
and the latency bottleneck are visible at a glance:

![Waterfall: span, step, LLM and tool bars on a shared time axis.](../img/tracer-timeline.png)

**Branches** appears when the run has a parent or children: it links to the
parent run and lists child runs (branch, outcome, duration) fetched from
`/api/traces/{id}/children`. The list API also accepts `branch=` and
`parent_run_id=` filters, and child ordering is oldest-first — no client-side
tree building needed.

The run overview uses compact, wrapping stat tiles. The **Artifacts** card is
collapsed by default; its `history` action opens a wide modal listing every run
and occurrence (`read`/`write`/`event`/relation/HITL) for that artifact. The
**Compare** action calls `/api/traces/{id}/compare?with=…` and renders metric,
agent, artifact, LLM-response and configured-field diffs against another run.

Chat runs stay independent (for replay/audit), while HITL links are explicit
trace data: a run records the `PendingQuestion` ids it asked in
`asked_question_ids` and the answered ids it resumed in
`resumed_question_ids` (plus a compat `resumed_question_id`; `Context.resume`
marks the next run). `TraceStore`/`PostgresStore` persist these lists and
migrate existing databases automatically. The timeline is built only from
trace-store rows/spans; it never loads `SessionStore` data. The run page shows
a **Human in the loop** chain for that run only (`Asked run → Answered run →
answer artifact`, including `human:{question_id}` bridge artifacts), scoped to
questions asked/resumed/answered by the selected run — historical
`PendingQuestion` reads in spans do not create cards — and `/sessions/{id}`
renders chronologically ordered runs as a chat transcript: user messages, HITL
cards with cross-run links, assistant replies, writes/reads and span summaries.
Span and commit reads record the artifacts a node's typed parameters actually
resolve (trigger/latest for scalar inputs, all matches for lists), keeping
repeated HITL runs compact. `GET /api/sessions/{id}/timeline` accepts
`include_artifacts=false` and `include_spans=false` for lighter payloads on long
sessions, while `GET /api/traces/{id}?span_limit=…&span_offset=…` loads trace
spans lazily. The
session timeline deliberately does **not** number turns or show previous/next
turn links: a `session_id` (for example a user UID) may be reused after the
app resets its session, so run order is shown by run id/time and HITL links,
not by a session-wide turn index. Legacy traces without the explicit id lists
are linked heuristically via `PendingQuestion`/provenance refs, once per
question.

### HITL ledger and inbox

For HITL-heavy applications the trace store also maintains a question-centric
**`hitl_questions`** ledger (SQLite/Postgres), derived automatically from the
same trace data: `asked_question_ids` / `resumed_question_ids`, `PendingQuestion`
span payloads (including legacy traces) and `human:{question_id}` artifacts.
Each row records the question/kind/schema, status (`waiting` / `answered` /
`expired`), asked and answered run(s), wait duration, resolution and typed
`resolution_data`, answer artifact, session/scope, plus optional actor/channel
metadata (`metadata["user"]`/`actor`/`answered_by`/`channel`) and a deadline
from `PendingQuestion.notes["expires_at"]`. SQLite backfills the ledger once for
existing runs; new exports update it in the same transaction as the trace. The
ledger is separate from trace retention (and is removed with its session).

`GET /api/hitl` serves a paginated, filterable question list (`status`, `kind`,
`q`, `session_id`, `scope`, `agent`, `requested_by`, `answered_by`, `min_wait_ms`,
`sort`, `order`) with waiting/answered/expired stats. The dashboard exposes it
as **`/hitl` (HITL inbox)**: stat tiles, status/search/agent/min-wait filters, a
table one row per question, and a slide-over detail panel
with the asked → answered → resolution chain, typed answer, schema, notes, and
links into the ask/answer runs and session timeline. A **Quarantine queue** tab
(`/hitl?tab=quarantine`, alias `/quarantine`) shows unresolved/resolved
`QuarantineMarker` rows with owner, age, status and an explicit disposition
form (`GET /api/quarantine`, `POST /api/quarantine/disposition`). The common
`/traces` table keeps its answer-above-ask grouped ladder for run-level
debugging.

Actor/deadline metadata: pass `metadata={"user": ..., "channel": ...}` on turns
and `metadata={"answered_by": ..., "channel": ...}` on answer turns to populate
the actor columns; add `notes={"expires_at": "<ISO-8601>"}` to a `Human[...]`
question to mark an overdue waiting question as `expired`.

**Causal chain** is the readable "why did this happen" view: `Runtime → agent`
on the triggering artifact, then each step with its LLM/tool calls, then the
commit. Click an event to focus and outline its span in Tree/Waterfall:

![Causal chain: runtime → agent → step → LLM/tool → commit, with steps named.](../img/tracer-causal.png)

### Portable reports (no FastAPI)

A trace is not tied to the dashboard. `RunTrace` renders itself:

```python
trace = await store.get(run_id)
print(trace.to_text())        # terminal
print(trace.to_markdown())    # PR comment / CI summary
print(trace.to_html())        # one self-contained file
```

The CLI mirrors this and can compare two runs:

```bash
reactifact trace traces.db <run_id> --format text
reactifact trace traces.db <run_id> --format html --out trace.html
reactifact trace traces.db <run_id> --against <other_id>
reactifact trace traces.db <run_id> --why
reactifact trace traces.db <run_id> --why --filter evidence
```

`--why` prints the run's scheduling decisions (`skipped_guard`,
`skipped_missing_input`, `event_unmatched`, `stage_enter`/`stage_settled`,
fallback/outcome); `--filter` narrows them. The same list appears in the
trace detail page and in `RunTrace.decisions`.

Tool policy decisions are recorded too: when `ToolLoop(tool_policy=...)` is
configured, each call writes a `tool_policy` decision (code/reason with
`action`, `code`, `tool`, `call_id`, `round` detail) before `guard_tool` runs,
so blocked calls explain whether they were denied by authz or require approval
(`APPROVAL_REQUIRED`/`FORBIDDEN`) in the trace and `--why`. The HITL loop
(`ToolUseHITL(tool_policy=...)` / `create_tool_agent(hitl=True, tool_policy=...)`)
writes the same `tool_policy` decision with `query_id`/`step` details before it
asks approval or blocks the call.


`flow.compile(config=RunConfig(traces=True))` or `RunConfig(traces="traces.db")` records every run without
building a `Tracer` by hand; `result.trace_id` and `await result.trace()` read
it back. This is the non-FastAPI path: scripts, notebooks and CI use the same
trace store.

### Audit receipts and what `context_hash` covers

`reactifact.audit.build_report(context, answer)` turns a finished run into a
portable receipt (`AuditReport`, JSON or Markdown): the answer content hash, the
provenance chain with per-artifact content hashes, relation edges, source
locators and `context_sha256`.

`context_hash` covers the canonical **state**: context version, every
artifact's id/type/version and canonical content hash, plus relations.
Timestamps (including transient envelope fields such as `resolved_at` and
`dispatched_at`) are excluded, so an identical state hashes identically. It is
not a hash of code, model or prompt: different prose changes the answer
artifact's content hash, but a semantically identical state produced by another
model, prompt or code version would hash the same.

Receipts therefore record those version markers alongside the hash:
`AuditReport.code_version` (`REACTIFACT_CODE_VERSION` when set, otherwise the
installed reactifact version), `model_id` (the configured provider's model or
class name), `prompt_version` and `metadata` (for example a domain
`policy_version`). Pass them explicitly to
`build_report(..., code_version="git:<sha>", model_id=..., prompt_version=...,
metadata={"policy_version": ...})`; in CI/deploy set `REACTIFACT_CODE_VERSION`
to the git SHA so every receipt from that deployment carries it. The hash
contract itself is also part of the schema: `AuditReport.hash_algorithm`
(`sha256`), `hash_canonicalization` (`canonical-json-v1`; a tag, not a claim of
RFC 8785 JCS) and `hash_scope` (context version, artifact id/type/version/content
hash, sorted relations, excluding timestamps and code/model/prompt/policy
versions), all rendered in Markdown. `code_version_dirty` records whether the
code tree was dirty (`True`/`False`, or `None` when unknown) from
`REACTIFACT_CODE_VERSION_DIRTY` or `build_report(..., code_version_dirty=...)`.
`register_canonicalizer(tag, fn)` registers an old canonicalizer so a receipt
can be re-derived with the tag stored on it (`hash_canonicalization` /
`canonicalization=` on `data_hash`/`context_hash`/`build_report`) instead of
keeping old branches in the main path; `canonical-json-v1` has a golden test
fixture in `tests/fixtures/legacy_canonical_json_v1/` (versioned header plus
manifest `file_sha256`/`canonical_sha256`, one-to-one directory/manifest
entries, and the legacy module path read from the manifest so a move is checked
too; a deliberate re-baseline shows old→new hashes in the diff and drift fails
with both hashes).

```python
from reactifact.audit import build_report, report_to_json

report = build_report(
    context,
    answer,
    prompt_version="classify:v2",
    metadata={"policy_version": "refund-policy:v3"},
)
print(report_to_json(report))
```

When materialization pins its extraction step, the provenance chain also
contains `SourceCapture` artifacts (`add_materialize_doc(..., capture=True)`,
or a source returning `resolve_captured`). `AuditReport.captures` lists each
capture's source locator, status, raw-source SHA-256 and size, source revision,
extractor identity/version/config hash, retrieval parameters and archive flag;
`report_to_markdown` adds a **Captures** table. `verify_capture_bytes(capture,
raw)` checks `raw` against `capture.raw_sha256`; `verify_extraction(capture,
raw, artifact_hash=..., extractor=...)` re-runs a deterministic extractor and
returns `match`, `drift` or `unverifiable` (partial/model/attested captures are
honestly unverifiable, never `verified`). `InMemoryCaptureStore` and
`FileCaptureStore` (`root/<sha[:2]>/<sha>`) archive raw bytes outside the
Context when `capture_store=` is passed. Optional `Attestation` records carry
`attestor_id`/`key_id`/`nonce`/`subject_sha256`/`output_sha256`/signature and
are checked by a verifier. Built-ins are `HmacAttestationVerifier(keys,
key_id=...)` — a standard-library HMAC-SHA256 adapter (`sign(...)` produces a
keyed `Attestation`; `verify(...)` checks subject binding, algorithm, key id
and constant-time signature) — and `HttpAttestationVerifier(url, ...)`, which
POSTs the attestation + subject to an external endpoint expecting
`{"valid": bool}` (fail-closed on errors; `transport=` accepts an `httpx`
`MockTransport`). Both satisfy `AttestationVerifier`; custom callables still
work. `duplicate_attestation_keys` flags
attestations that share a key/identity and `duplicate_attestation_outputs`
flags byte-identical outputs under distinct principals. `CaptureReceipt`
surfaces `attestation_key_collisions` and `attestation_output_collisions`
(output collisions are omitted for deterministic extractors, where identical
output is expected). These are flagged signals, not proof of attestor
independence, truth or attachment to the world. Captures contain no wall-clock
timestamp (artifact `created_at` carries it), so enabling capture keeps
`context_hash` reproducible. Extraction quality is calibrated separately with
frozen fixture manifests; see [Testing](testing.md).

When a same-`Context` retry follows an ambiguous join, `ReplayDrift` records the
state/candidate diff; `allow_drift=True` requires a reason/actor and yields
`mode="fresh_after_drift"`. Call `record_replay_provenance(context, drift)`
before starting the retry: `AuditReport.replays` (and the **Replay provenance**
Markdown table) then shows whether the run was a true `replay` or a
drift-accepted fresh run, with expected/actual `context_sha256`, actor and
reason. An optional namespaced `reason_code` (`core.*` / `app.<name>.*`) adds a
queryable token beside the free-text reason: writes accept only registered
active codes (`register_replay_reason_code` / `deprecate_replay_reason_code`,
`CORE_REPLAY_REASON_CODES`); reads preserve unknown or future codes and classify
them as `unclassified` (`classify_replay_reason_code`,
`export_replay_reason_codes` for an audit hand-off snapshot). Deprecated codes
stay readable/exportable through the retention window but reject new writes.

Typed `ExpectationManifest` artifacts (seeded before the first turn for flows
with node-level expectations) are surfaced by
`AuditReport.expectation_manifests`; `FLAG` failures add typed
`ExpectationResult` artifacts to `AuditReport.expectation_results`. Both are
rendered in the Markdown receipt, so an auditor can compare the recorded
outcome with expectations committed before execution. `QUARANTINE` failures
also add typed `QuarantineMarker` artifacts, and explicit waiver decisions
appear as `expectation_waived` / `expectation_waiver_expired` trace decisions
while `flow.describe()` lists waiver records. `quarantine_queue(context)` lists
markers still awaiting an explicit `record_quarantine_disposition(...)`
(`acknowledged`/`compensated`/`released`/`expired`); `prune_quarantine(...)` is
the explicit admin retention helper returning a dry-run/actual report with
refusals and digest, erasing aged payloads via `Context.erase` + `Tombstone`
while keeping markers by default. The trace-store projection adds a
**Quarantine queue** tab to the `/hitl` inbox (`/api/quarantine`,
`POST /api/quarantine/disposition`) with owner/status/age filters and disposition
actions; `QuarantineMarker.owner` comes from `Expectation.owner`, and
`reactifact quarantine <traces.db>` mirrors the queue for CI (`--fail-on-open`). A `warn_until` expiry promotes
the gate to `error` and surfaces an `expectation_stage_promoted` validation
notice (with owner/deadline and any expired/active acknowledgment) even when
there are no violations; `flow.describe()` shows the effective stage, owner,
canonical `artifact_type_id` and `ExpectationStageAck` records. The `/contracts`
page renders an **Expectations** dashboard section with manifest hash, waiver
policy, effective stages, owners/deadlines, waivers (including self-renewal
streaks/threshold flags) and acknowledgments; `/api/contracts` exposes the same
data as JSON. Validation JSON includes `stage_ack_summary` and contracts JSON
includes `expectation_stage_ack_summary` (`total`, `active`, `expired`,
`indefinite`, `active_expiring`), derived by one helper shared with the
dashboard: `active = indefinite + active_expiring` and
`total = active + expired`. `active_expiring` means active time-bounded
acknowledgments (`expires_at` set), not a "next 7 days" window.

Contracts payloads are schema version 2 (`CONTRACT_REPORT_SCHEMA_VERSION = 2`)
and require a `review_view` object (`mode`: `live` or `as_of`; echoed `clock`,
`historical`, `as_of`, `generated_at`, optional `review_within_seconds`).
Passing `?as_of=...&review_within=7d` to `/contracts`, `/api/contracts` or
`/contracts.md` (or `reactifact contracts --as-of ... --review-within ...`)
renders an opt-in read-only historical view with expiring-soon ack IDs/count.
The contracts UI keeps search, graph view (`?q=`, `?view=`) and anchors in the
URL, offers **Copy link**, **Snapshot** (`GET /api/contracts/snapshot`) and
**Diff snapshot** (`POST /api/contracts/diff`) to review added/removed/changed
wiring, filters/sorts the Expectations table (`needs attention`, error stage,
promoted, expiring soon, owner, severity/deadline/owner/id), exposes review
`as_of`/`review_within` controls, and links each node to
`traces?agent=<name>` when cross-links are enabled (standalone contracts
routers emit no dangling traces link).
all time-derived fields in that view use the same `as_of`. Legacy payloads
without `review_view` stay readable via `review_view_from_payload(...)` as
`mode="unknown"`/`legacy=True`, never implicitly live; `strict=True` rejects
legacy or schema-incomplete payloads explicitly.

`TableSnapshot` artifacts (warehouse/table reads with `query_sha256`,
`result_sha256`, `snapshot_id`/`as_of` and environment metadata kept separate)
are collected by `AuditReport.table_snapshots` and rendered as a **Table
snapshots** section in the Markdown receipt. `SQLiteWarehouseSource` and
`PostgresWarehouseSource` are live `WarehouseSource` adapters (read-only SQL,
engine/environment metadata, Postgres snapshot identity); see
[Testing](testing.md) for `WarehouseSource` capture and the verification
verdicts (`match`, `drift`, `unverifiable`, `same_extraction_newer_engine`,
`environment_drift`).

## Composing observability surfaces

For custom FastAPI apps, mount traces, contracts, metrics, online evaluation
and knowledge together with one helper instead of wiring each router by hand:

```python
from reactifact.web import create_observability_router

app.include_router(
    create_observability_router(
        traces=trace_store,                 # TraceStore/PostgresStore/path
        contracts=pipeline_or_chat,         # Flow/Application/Chat/ContractReport/groups
        metrics=metrics,                    # optional
        online_eval=evaluator,              # optional
        knowledge=(docstore, index, ledger),# optional
        prefix="/ops",                      # optional shared prefix
        dependencies=[Depends(auth)],       # optional shared guards
    )
)
```

`mount_observability(app, ...)` is the `app.include_router(...)` shorthand.
Cross-links between traces and contracts are enabled automatically only when
both surfaces are present; standalone `create_trace_router`/
`create_contracts_router` stay link-free by default (`contracts_url=`/
`traces_url=` opt in explicitly).

### Retention (disk and audit)

`RetentionPolicy` controls what the store deletes:

```python
from reactifact.tracing import RetentionPolicy

store = TraceStore(
    "traces.db",
    retention=RetentionPolicy(
        max_runs=5000,            # newest unprotected runs
        max_age_days=30,          # TTL, even inside max_runs
        keep_failed=True,         # never delete failed/stopped
        keep_tags=frozenset({"incident", "bad-prompt"}),
    ),
)
```

Automatic retention runs on export (amortized for large limits; small limits
prune on every export) and explicit `prune()` always runs. The CLI is the ops
path:

```bash
reactifact traces prune traces.db --keep 5000 --days 30 --dry-run
reactifact traces prune traces.db --keep 5000 --days 30 --keep-failed --keep-tag incident
```

Protected runs (failed, tagged) do not count against `max_runs`; they can make
the store larger, by design.

### Sampling (production volume)

`Tracer(sample=...)` applies tail sampling before any sink sees the run:

```python
from reactifact.tracing import SamplingPolicy, Tracer

tracer = Tracer(
    store=store,
    sample=SamplingPolicy(
        rate=0.01,                       # 1% of successful runs
        always_on_error=True,            # keep all failed/stopped runs
        always_if=lambda t: t.duration_ms > 3000,
    ),
)
```

Sampling is deterministic by run id, so a given run is consistently in or out
of the sample. Use `rate=1.0` for dev/test and a low rate plus
`always_on_error` in production.

### Reviewing runs: tags and notes

The dashboard is also the **review surface**. After inspecting a trace you mark
the run with a tag (`bad-prompt`, `hallucination`, `needs-review`, …) and an
optional note describing what is wrong / what to change. Tags live in the store,
not in the runtime — they are annotations attached to a `run_id` *after* the
fact, so the immutable trace the runtime produced is never rewritten.

- The list page shows tag facets with counts (click to filter), tag chips per
  run, free-text search (run / session / agent / error), sortable columns
  (click a header), token and latency rollups, a live toggle and a JSON export
  of the current filter. Every filter/tag/sort/page lives in the URL, so a view
  is a **shareable link**; name one and it is kept as a **saved view**.
  **Live updates** use Server-Sent Events (`GET /api/events`, JSON events with
  `kind` `run`/`delete`/`tag`/`quarantine`, monotonic `cursor` and optional
  `scope`/`session_id` filters) with a client `EventSource` and automatic
  polling fallback when SSE is unavailable. Updates preserve filters, scroll
  and open drawers instead of reloading the page; when the user is paging or
  has selected rows, a **N new trace updates** banner offers an explicit
  refresh instead of jumping the table.
- **Group by** selects `HITL ladder` (default), `flat`, `session` (collapsible
  aggregate headers with run/error/token/duration totals) or `branch tree`
  (`parent_run_id` nesting). The choice is stored in the URL.
- Runs with HITL are grouped in the common traces table as an outlined group
  (`tbody.hitl-group`): with the default newest-first sort the resolving
  answer run is shown first (green `HITL answer` badge, `resolves #ask` link)
  and the original ask run sits indented below it with a `↳` ladder marker
  (`HITL ask`, `answered`/`waiting`). Chained HITL runs form a descending
  staircase (terminal answer → intermediate → original ask); a waiting question
  gets an amber group outline. With ascending time sort the ask comes first and
  the answer is indented below. Grouping keeps the usual row links, checkboxes,
  tags and table sorting/filter controls.
- A **sessions** page (`/sessions`) groups runs by `session_id` with run count,
  total duration, tokens and last-seen, and opens the linked conversation
  timeline `/sessions/{id}` (each run also links to the filtered trace list).
- The run page has a **Review** card: add/remove tags, each with a note.
- **Tree ↔ Waterfall**: the run's work is shown either grouped by agent, or as a
  hierarchical Gantt waterfall (`span → step → LLM/tool`) with start offset and
  width by latency, making parallelism and the latency bottleneck obvious.
  Waterfall controls add **first error**, **slowest span** and **critical
  path** jumps/highlighting plus zoom (50–300%). Clicking a causal-chain event
  jumps to and outlines its span in the active Tree/Waterfall view. The run page
  also has **scenario** (export a `TraceScenario` JSON fixture with seed-type
  selection, `redact_field` and `max_string_chars` via
  `GET /api/traces/{id}/scenario`) and keeps live updates preserving open
  details/scroll.
- In-trace search filters spans/agents/LLM text; **copy link**, **copy JSON**
  and a raw **JSON** view are one click away.
- The traces table stays responsive: empty `workspace`/`tags` columns are
  hidden, extra configured columns truncate with a tooltip, and numeric
  columns collapse to content width. Select several runs to tag/untag, export
  (JSONL) or delete them in bulk.
- Usage/error rollups: `/api/traces` returns `llm_calls`, `tool_calls`,
  `error_count` and `max_span_ms` per run; it filters by `agent`, `has_errors`,
  `min_duration_ms`/`max_duration_ms`, `min_tokens`/`max_tokens` and sorts by
  `tokens`, `errors`, `llm_calls`, `tool_calls` or `max_span_ms`.
- The run page has a collapsed **Artifacts** card with per-artifact history
  opened in a wide modal (`/api/artifacts/{id}/runs`) and a **Compare** action
  (`/api/traces/{id}/compare?with=…`) showing metric/agent/artifact/LLM/field
  diffs against another run; the same page offers **compare previous run in
  session**, persists the active Tree/Waterfall view + search/quick filter in
  the URL, and live-refreshes on store events.
- **Compare selected** on the traces list (2–8 runs) opens `/traces/compare`
  backed by `GET /api/traces/compare?ids=…&baseline=…`: metrics matrix with
  deltas, per-run agent rollups, pairwise artifact/content and LLM-response
  diffs, a shareable baseline selector and a pointer to the **first
  divergence** (outcome → metrics → agents → artifacts → LLM calls).
- `manage tags` renames, recolours or deletes a tag across every run.

```text
GET    /api/traces?tag=bad-prompt&tag=review&tag_mode=all&q=refund&sort=tokens&has_errors=true
GET    /api/tags                       # facets: name, colour, count
POST   /api/traces/{id}/tags           # {tag, note}
DELETE /api/traces/{id}/tags/{tag}
POST   /api/traces/tags                # bulk: {run_ids, tag, note}
POST   /api/traces/tags/remove         # bulk: {run_ids, tag}
POST   /api/traces/delete              # bulk: {run_ids}
PATCH  /api/tags/{name}                # {new_name, color}
DELETE /api/tags/{name}
GET    /api/events                    # SSE live changes (?scope=&session_id=)
GET    /api/traces/export              # full traces for the current filter or ?ids=...; format=json|jsonl
GET    /api/traces/compare?ids=a&ids=b&baseline=a  # multi-run compare (2–8 runs)
GET    /api/traces/{id}/scenario     # TraceScenario JSON (seed_type/redact_field/max_string_chars)
GET    /api/traces/{id}/compare?with={other}
GET    /api/artifacts/{id}/runs        # runs and occurrences for one artifact
GET    /api/sessions                   # runs grouped by session, with rollups
GET    /api/sessions/{id}/runs         # chronological runs of one session
GET    /api/sessions/{id}/timeline     # ?include_artifacts=false&include_spans=false for lighter payloads
GET    /api/hitl                       # question-centric HITL ledger
GET    /api/quarantine                 # quarantine review queue (owner/status/age filters)
POST   /api/quarantine/disposition     # {marker_id, disposition, actor, reason, note, scope, session_id}
```

Both backends implement the same annotation API: SQLite keeps `tags`/`run_tags`
tables (created and migrated automatically), Postgres mirrors them as
`TEXT`/`TIMESTAMPTZ` with cascading deletes. Point `create_trace_router` at
either and the review workflow behaves identically.

### Configurable columns from artifacts

Give the traces table columns pulled from the run's artifacts — e.g. the user's
question and the final answer:

```python
from reactifact.tracing import TraceColumn

app.include_router(create_trace_router(
    store,
    columns=[
        TraceColumn(label="Question", agent="route", type=UserMsg,
                    field="text", direction="read"),
        TraceColumn(label="Answer", type=ChatReply, field="text"),
    ],
))
```

A `TraceColumn` names the column and where its value comes from: which agent's
span, which artifact `type` (a class or its name), `direction` (`read` / `write`
/ `any`), and a dotted `field` into the artifact's data. A list step takes its
first element unless an explicit index is given, so `sources.title` means
`sources[0].title` and `sources.1.title` the second. Several matches: `index`
defaults to the last. A missing artifact, a `—` default, or JSON cut off by the
trace size limit all fall back to `default`.

Filters are composable:

- `agents=("route", ...)` / `exclude_agents=(...)` (and the legacy single
  `agent=`) select spans by agent;
- `event_artifact=True` keeps only the artifact that triggered the span
  (`span.event_artifact_id`) — useful when memory nodes read historical
  `Question` artifacts from earlier turns;
- `op_types=("create", "update")` restricts artifact operations; `delete`
  tombstones and empty write payloads never overwrite an earlier value by
  default.

`scope="session"` resolves a column **as of** the row's run: it looks at every
run up to and including that one, in chronological order, instead of just the
row's run. The read order is reversed, so the triggering artifact (recorded
first) is treated as the most recent and the default `index=-1` means "latest
so far". A chat is many turns, and a HITL clarify splits one exchange into two
runs (the ask turn, then the resume turn).

For a HITL answer run, use relation-aware scope to pull values from the ask run:

```python
TraceColumn(
    label="Question",
    type=UserMsg,
    field="text",
    direction="read",
    event_artifact=True,
    scope="related_run",
    follow="resumed_question",
)
```

`related_run` follows `resumed_question_ids` back to the run that asked the
question and uses its spans (falling back to the row's own run when there is no
resume), so `Question` is visible on both the ask and answer rows. The reverse
direction, `follow="answered_question"`, follows an ask run forward to the run
that answered it — useful for showing the user's `PendingQuestion.resolution`
(a "User reply" column) on both rows as well.

For a chat table, `chat_columns()` builds the common timeline-backed columns from
`build_session_timeline` without hand-picking artifact filters:

```python
from reactifact.tracing import chat_columns

create_trace_router(
    store,
    columns=chat_columns(),  # User message, Assistant message, HITL question, HITL answer
)
```

`chat_columns(only=("user_message", "hitl_question"), labels={...})` selects or
renames the presets.

Columns are computed server-side per run and returned in each `/api/traces`
item as `fields` (`GET /api/columns` lists the labels). The dashboard renders
them in the list (with a **column chooser**, visibility persisted per browser)
and, on the run page, as a **Fields** card — so the question/answer (and a HITL
clarify, e.g. a `PendingQuestion` column) are visible on the run too, not just
the list. Values
come from the JSON persisted with each span, clipped by
`TraceLimits(max_data_chars=…)` on the tracer (default 1500 chars; `None`
disables the clip) — raise it if a deep/large field must resolve.

The `devops` and `repair` examples wire this up (`Question` + `Answer`, and the
latter also `Stage` + a pending HITL `Pending`); `devops` uses `related_run` so
a HITL `Question` stays visible on the resumed answer row.

### Multiple trace dashboards in one app

A router's `columns` list is table-wide. When chat and MCP artifacts have
different shapes, mount separate trace routers over the same store — each with
its own prefix, `scope`, `columns` and `dashboard_id`:

```python
from reactifact.mcp import mcp_columns
from reactifact.tracing import chat_columns
from reactifact.tracing.web import create_trace_router

app.include_router(
    create_trace_router(
        store,
        scope=f"{environment}:{app_type}",
        columns=chat_columns(),
        dashboard_id="chat",
    ),
    prefix=f"{prefix}/dashboards/chat",
)
app.include_router(
    create_trace_router(
        store,
        scope=f"mcp:{environment}:{app_type}",
        columns=mcp_columns(),
        dashboard_id="mcp",
    ),
    prefix=f"{prefix}/dashboards/mcp",
)
```

Distinct prefixes avoid route collisions; `scope` limits each dashboard to its
own runs; `dashboard_id` namespaces the browser's column-visibility and
saved-view preferences so the dashboards do not overwrite each other. The store
(and its tags) is shared; omit `scope` for an unscoped admin dashboard. See the
`chat_mcp` example for a runnable chat + MCP app wired this way.

### Langfuse and Postgres as additional sinks

A trace can go to several places at once via `CompositeTracer`, passed to the
`Runtime`. `Tracer`s are thin: `on_turn_begin` → `on_span` → `on_turn_end`
(only `on_turn_end` performs I/O; sinks `export` asynchronously).

```python
from reactifact import Application
from reactifact.runtime import Runtime
from reactifact.tracing import LangfuseTracer, PostgresStore, Tracer, TraceStore

runtime = flow.compile().runtime(
    ctx,
    tracer=[
        Tracer(store=TraceStore("traces.db")),          # local dashboard
        LangfuseTracer(public_key="...", private_key="...",
                       host="https://cloud.langfuse.com"),
        Tracer(store=PostgresStore(dsn="postgresql://…")),  # pg extra required
    ],
)
```

Spans are delivered once per turn end (delivery-once semantics); the Langfuse
tracer maps read/write summaries into `input`/`output`, so the timeline is
readable in their UI; each step run the agent performed also becomes a child
observation, so the waterfall shows the `Consume → node` steps. The SQLite
`TraceStore` stays a source for the web dashboard; Postgres mirrors the same
`runs`/`spans` schema.

Postgres tables live in the **`reactifact`** schema by default (`runs`, `spans`,
`tags`, `run_tags`, `hitl_questions`), created on demand. Pass `schema="public"`
or `schema=None` to keep legacy unqualified/search_path tables, or another
simple identifier to namespace them differently. If legacy tables exist in the
connection's current schema and the target `reactifact` schema is empty,
initialization raises an actionable error instead of silently showing empty
tables — move them with `ALTER TABLE public.<table> SET SCHEMA reactifact` (or
select `schema="public"`).

Both `TraceStore` and `PostgresStore` implement `TraceReader` (async
`query`/`get`), so `create_trace_router` works against **either**: point the
dashboard at `PostgresStore(dsn)` to view traces written to Postgres without a
local SQLite file.

For a Postgres store serving many concurrent sessions, connections are pooled
per event loop (`max_connections=`, default 4), span inserts are batched with
`executemany`, and automatic retention pruning is amortized. `PostgresPool`
(`reactifact.postgres`) is the shared async pool: pass `pool=` to
`PostgresStore`/`PostgreSQLKVBackend` so traces, sessions and custom queries
reuse one bounded connection set; closing a borrowing store leaves the pool
open (the owner calls `await pool.aclose()`). `pool.ping()`/`store.ping()` is a
`SELECT 1` health check; pools and lifecycle methods are per event loop. Keep
sink I/O off the turn's critical path with background export:

```python
from reactifact.tracing import PostgresStore, Tracer

store = PostgresStore(dsn="postgresql://…", max_connections=8)
tracer = Tracer(
    store=store,
    background=True,
    background_workers=4,
    background_batch_size=32,   # worker drains up to N queued runs per commit
)
# ... await tracer.flush() / await tracer.aclose() at shutdown
# ... await store.aclose() to release pooled connections
# tracer.background_stats -> queued/enqueued/exported/failed/dropped
```

`RunConfig(traces=store, trace_background=True)` (or `traces=True`) applies the
same flag to the tracer the framework builds; `Application.aclose()` and
`Chat.aclose()` flush queued traces automatically. The background queue is
bounded (`background_queue_size=`, default 1024) and drops with a warning when
saturated (`tracer.background_stats` exposes queue/delivery counters);
synchronous export remains the default for scripts/tests that read a trace
immediately after a run. Batch export uses `export_many` when a sink provides it
(`PostgresStore`/`TraceStore` do), falling back to per-trace export if a batch
fails. For long traces, `TraceLimits` keeps span/ref volume bounded.

Dashboard bulk reads use `get_many`: session timelines and exports fetch runs,
spans and annotations in bulk (`ANY(%s)` on Postgres) instead of calling `get`
per run, and Postgres column extraction batches span queries per page/session.

### `OTLPTracer`: any OTLP/HTTP collector

`LangfuseTracer` is Langfuse-specific (its own `langfuse.*` attribute
namespace). `OTLPTracer` exports the same run as vendor-neutral spans —
GenAI semantic-convention attributes only (`gen_ai.*`, plus a
`reactifact.*` namespace for reads/writes/provenance) — to any OTLP/HTTP
collector: Jaeger, Tempo, Honeycomb, Datadog Agent, a local
`otel-collector`, ...

```python
from reactifact import Application
from reactifact.tracing import OTLPTracer

runtime = flow.compile().runtime(
    ctx,
    tracer=OTLPTracer(endpoint="http://localhost:4318/v1/traces"),
)
```

No `opentelemetry-sdk` dependency — like `LangfuseTracer`, it POSTs the
OTLP/HTTP JSON payload directly over `httpx` (already a core dependency), so
this needs no extra to install. Pass `headers=` for a collector that
requires auth.

**LangSmith** ingests OTLP and maps the `gen_ai.*` conventions:

```python
OTLPTracer(
    endpoint="https://api.smith.langchain.com/otel/v1/traces",
    headers={
        "x-api-key": os.environ["LANGSMITH_API_KEY"],
        "Langsmith-Project": "my-project",   # optional (default: "default")
    },
)
```

Self-hosted LangSmith uses `https://<your-host>/api/v1/otel/v1/traces` with the
same headers.

**SigNoz** takes OTLP/HTTP directly — no key self-hosted:

```python
# self-hosted
OTLPTracer(endpoint="http://<signoz-host>:4318/v1/traces")
# SigNoz Cloud
OTLPTracer(
    endpoint="https://ingest.<region>.signoz.cloud:443/v1/traces",
    headers={"signoz-ingestion-key": os.environ["SIGNOZ_INGESTION_KEY"]},
)
```

The same works for Jaeger, Tempo, Honeycomb, Datadog and a local
`otel-collector`. To fan out to several back ends at once — or to redact
before export at the collector — point `endpoint` at an OpenTelemetry Collector
and let it route; `RuntimeResources.redactor` already strips trace text before
it leaves the process (see [Redacting sensitive data](#redacting-sensitive-data)).

## Metrics (Prometheus)

Traces answer "what happened in *this* run"; metrics answer "how are runs doing
overall" — the numbers you alert on. `reactifact.metrics` has no dependency
beyond the core: an in-process collector plus a `Tracer` that fills it, and a
`/metrics` router.

```python
from reactifact import Application
from reactifact.metrics import Metrics, MetricsTracer, create_metrics_router

metrics = Metrics()
runtime = flow.compile().runtime(ctx, tracer=MetricsTracer(metrics))
app.include_router(create_metrics_router(metrics))   # GET /metrics
```

It records, per finished turn: `reactifact_runs_total{outcome}`,
`reactifact_budget_exceeded_total{outcome}`, `reactifact_agent_runs_total{
agent,status}`, `reactifact_agent_latency_seconds{agent}`,
`reactifact_llm_calls_total{provider,model,agent}`,
`reactifact_llm_tokens_total{kind,provider,model}`,
`reactifact_llm_errors_total{provider,model}`,
`reactifact_decisions_total{code}`, `reactifact_invocations_total{event}`
(claimed/replayed/stale_reclaimed/conflict/completed/fenced_out),
`reactifact_tool_calls_total{tool,status}`,
`reactifact_tool_errors_total{tool}`,
`reactifact_tool_latency_seconds{tool}`, and — with
`MetricsTracer(metrics, pricer=…)` — `reactifact_llm_cost_total{provider,model}`.

Straight from the span's reads/writes/edges you also get **domain-adjacent**
counters with no app code — `reactifact_artifacts_written_total{type,op}`,
`reactifact_artifacts_read_total{type}`, `reactifact_relations_total{relation}`
— so whatever artifact types and relations the app uses (e.g. an
`Answer`/`Evidence` pair and `supported_by`) show up automatically.

For app-specific signals (a route, a refusal, a source), record them from a
produce through `RuntimeResources.metrics` — a no-op sink until configured, so
there is no `None` to check:

```python
from reactifact import Application
metrics = Metrics()
runtime = flow.compile().runtime(
    Context(resources=RuntimeResources(metrics=metrics)),
    tracer=MetricsTracer(metrics),
)

# inside a step, at the decision point:
context.resources.metrics.increment("route_total", route=route)
context.resources.metrics.observe("docs_found", len(docs), source=source)
```

`Metrics.render()` emits the Prometheus text exposition directly (no
`prometheus_client`), so `create_metrics_router` just serves it; `MetricsTracer`
also composes with the sinks (`tracer=[Tracer(store=TraceStore(…)), MetricsTracer(metrics)]`).
As with traces, only **state-changing** agents emit spans, so a settle-only
generation isn't counted.

## Emission model

- Only **state-changing** agents emit spans (a pure read/verify step emits
  nothing — less noise).
- One `Tracer` per `CompositeTracer`: hand the same composite to multiple sinks.
- `on_turn_end` is the single delivery point: a new `astream`/`arun` advances the
  run id (a re-run counts as a new run), and each turn's trace is finalized once.

### Live lifecycle hooks

A finished `RunTrace` is the source of truth, but a UI often needs to show work
*while it happens*. `Tracer` exposes optional, sync, best-effort hooks:

```python
class LiveTracer(Tracer):
    def on_agent_start(self, agent, event, reads): ...
    def on_agent_retry(self, agent, attempt, error): ...
    def on_tool_start(self, tool, args): ...   # args is redacted or None
    def on_tool_end(self, run): ...             # ToolRun
    def on_commit(self, commit): ...            # after the patch is applied
```

They are called alongside the existing `on_turn_begin`/`on_span`/`on_turn_end`.
Keep them non-blocking (enqueue to a bounded queue; do the I/O elsewhere): an
exception in a hook is logged and swallowed, so observability can never fail the
run.

### Streaming LLM calls

`RecordingLLM` records `complete()` and `stream()` calls. A streamed call is
recorded **once**, after the stream ends (or is closed), with the concatenated
text, terminal token usage and any error; the stored response is clipped to
`TraceLimits.max_data_chars` (default 1500). The per-chunk overhead is one async-generator
frame, no per-token recording.

### Typed run events (`astream_events`)

`Runtime.astream()` is the legacy status stream (`ProgressEvent`: run start,
status text, run end). For a live UI/Studio, use `astream_events`, which yields
typed `RunEvent`s and selects what you need:

```python
async for event in runtime.astream_events(
    stream_mode=["debug", "updates", "values", "messages"]
):
    match event:
        case AgentStart(agent=name): ...
        case ArtifactWrite(writes=writes): ...
        case LLMDelta(delta=text): ...
        case RunEnd(outcome=outcome): ...
```

| mode | events |
| --- | --- |
| `custom` | `CustomEvent` — `Context.announce(...)` |
| `updates` | `ArtifactWrite` after each committed patch |
| `values` | `Values` — context diff after each commit |
| `debug` | `GenerationStart`, `AgentStart`, `AgentRetry`, `AgentEnd`, `ToolStart`, `ToolEnd` |
| `messages` | `LLMDelta` chunks (streamed, or one final delta for `complete()`) |

`RunStart`, `RunEnd` and `RunFailed` are always emitted; a failed run yields
`RunFailed` and then re-raises the original exception. Events are best-effort:
the internal queue is bounded and drops the oldest item rather than
back-pressuring the runtime.

### Workspace scope and metadata

A shared trace store can serve several workspaces. Stamp runs either on the
runtime or per request:

```python
Runtime(..., trace_scope="workspace-42")
# or, per turn:
await runtime.arun(request={
    "workspace_id": "workspace-42",
    "trace_metadata": {"user_id": "u1", "agent_version": "v3"},
})
```

`RunTrace.scope` and `RunTrace.metadata` are stored with the run;
`store.query(scope="workspace-42")` and `store.sessions(scope=...)` filter by it
(also exposed as `?scope=` on the dashboard API). `trace_scope` wins over
`request["workspace_id"]`.

When one application is one workspace, set the scope once instead of on every
turn:

```python
app = Application(
    pipeline,
    config=RunConfig(workspace_id="research", traces=shared_store),
)
```

`Application`/`Chat` stamp `workspace_id` onto every run. Mount several such
apps with `create_workspace_app([...], traces=shared_store)`: each one gets a
`create_trace_router(store, scope=workspace_id)` dashboard, so foreign trace
ids are 404s, and a shared store can still back an optional unscoped
`/admin/traces`. `TraceStore`/`PostgresStore` also expose `scopes()`,
`scope_stats()` and `prune(scope=...)` for per-workspace retention; a
`TraceStore` path/`True` is owned by its app, while a passed instance is
borrowed and closed by the composition root.

## Logging

reactifact writes structured, **correlated** logs under the `reactifact.*`
logger namespace and stays silent until you turn it on (a library never
configures the root logger):

```python
import sys

from reactifact import configure_logging

configure_logging()               # INFO, human-readable, to stderr
configure_logging(json=True)      # one JSON object per line
configure_logging(level="DEBUG", stream=sys.stderr)
```

Inside a turn, records carry `run_id` and `session_id`; `generation` advances
as generations run, `agent` is attached while an agent executes, and
`request_id` is included when supplied via
`runtime.arun(request={"request_id": …})` (HTTP pipeline/chat routes inject it
from `X-Request-ID` / the request-id middleware). Add your own fields with
`bind(...)`:

```python
from reactifact import bind, get_logger

log = get_logger(__name__)

with bind(tenant="acme", user="bob"):
    log.info("handling request")
```

`get_logger(__name__)` keeps framework names under `reactifact.*` and maps
application names to `reactifact.app.<name>`, so app logs share the configured
handler, formatter and correlation context. Levels: `run started` /
`run finished` and `action dispatched` are `INFO`; per-generation and
per-agent completion are `DEBUG`, and a failing agent or a failed dispatch is
`WARNING`. Logs are **metadata** — artifact data and prompt contents are never
logged. Logs do not pass through `Redactor`; avoid putting secrets in messages
or extras. Logging complements tracing: a `RunTrace` is the durable audit of a
run; these logs are what an operator tails while it happens.

## Tracing never fails the run

Observability is **best-effort by contract**. A sink that is unreachable
(Langfuse down, Postgres refusing connections), a custom `Tracer` callback that
raises, or a malformed trace payload is caught, logged as a warning, and
skipped — the business run completes normally and the next turn is traced as
usual. When several sinks or tracers are configured, a failing one never
prevents the others from receiving the trace. Losing observability should never
mean losing the run it was only supposed to observe.

## Redacting sensitive data

Traces leave the process (SQLite, Postgres, Langfuse, a dashboard); the
working `Context` — and, when a session is saved, the resumable conversation —
does not. Set `redactor=` on `RuntimeResources` to scrub the text that
*leaves*: artifact `data`, LLM `messages`/`response`, and span/LLM `error`.
The live state and persisted sessions are deliberately **not** redacted —
masking the working copy would corrupt a conversation that is supposed to
resume. Structured logs are not passed through `Redactor` either; see
[Logging](#logging).

```python
from reactifact import RuntimeResources
from reactifact.redaction import RegexRedactor

resources = RuntimeResources(llm=from_env(), redactor=RegexRedactor())
```

The built-in `RegexRedactor` is conservative on purpose — email, US SSN, IBAN,
`Bearer` tokens and `sk-…`-style API keys — so it never masks a legitimate
financial figure; pass `patterns=[(name, regex), …]` for a project's own
formats (cards, phones, …). Any object with a `redact(text: str) -> str` method
satisfies the hook, so a PII service drops in without subclassing. `None` (the
default) leaves traces byte-for-byte as before.

Tool observations are *not* trace text — they go back into the model's prompt.
If tools can return secrets, pass `redact_tool_outputs=True` to
`reactifact.tools.ToolLoop` (or the deprecated `recipes.run_tool_loop`): it
applies the same `resources.redactor` before the observation is fed to the LLM
and recorded on `ToolLoopResult.observations`.

## Progress events (UI reactivity)

For the animated "Думаю… / Составляю план… / Считаю смету…" lines, inject
`progress: Progress` into a step and call it:

```python
async def run(self, question: Artifact[Question], progress: Progress) -> Evidence:
    progress("Ищу в документации…")
    ...
```

`Progress` is a thin view over `Context.announce(message, kind=..., **payload)`:
both publish `ProgressEvent`s on the `EventHub`, which the runtime yields to the
SSE stream. `Context.announce` stays available for code that already holds a
`Context` (servers, dispatchers, recipes); a step that only needs to announce
should take `Progress` instead of the whole `Context`.

`kind` is normally a `ProgressKind` constant: `STATUS` (app progress), `AGENT`
(framework-internal), `TOOL` (tool lifecycle), plus the runtime's `RUN_START`/
`RUN_END`; an app-defined string still works. Tool producers (`ToolUse`,
`ToolUseHITL`, `ToolLoop`) emit `TOOL` with `phase` (`start`/`end`), `tool`,
`ok` and `latency_ms` in `data`, so a UI can draw one step per call instead of
parsing messages:

```python
async for event in runtime.astream():
    if event.kind == "tool":
        yield sse("tool", {"message": event.message, "data": event.data})
    elif event.kind == "status":
        yield sse("status", {"message": event.message, "data": event.data})
```

`Chat` maps the same split to `ChatEventKind.TOOL`, keeps `event.data` on
`ChatEvent.data`, and `reactifact.web.create_sse_response(events, …)` wraps an
`SSEEvent` stream with keep-alive `: ping` comments, one `error` frame on a
producer crash, and a terminal `done`. Client-side handling of the new frame
and the SSE defaults is in the [0.38 migration guide](migration-0.38.md).

`announce` is not a log — it is a *first-class UI channel* that the web demos
consume verbatim.
