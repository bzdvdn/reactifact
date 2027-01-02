# Roadmap

reactifact is pre-1.0 with one maintainer. This page is the honest current state
of “what’s next” — not a wishlist. Released changes live in
[CHANGELOG.md](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

_Last reviewed: 2027-01-02 (0.47.0 released; 0.48 changes in progress)._

## Now

- **Typed Flow graph is the public model.** `Flow`/`FlowStage`/`Stage`,
  native compiled scheduler, lifecycle ports, event-aware contracts, resumable
  HITL/outbox, provenance, branching/merge and deterministic replay are the
  runtime. The legacy `Pipeline`/`BaseNode`/`Step`/`Group` authoring layer is
  removed from `reactifact/`.
- **Keep the public story and docs in sync.** README, concepts/why/comparison,
  this roadmap, `docs/constitution.md`, `docs/decisions/`, API/reference pages,
  recipes/providers/MCP/testing docs, and the packaged Agent Skills describe the
  same typed Flow graph, tool loops, scenarios/evals, traces and replay. The
  0.46 migration guide covers the two breaking changes; older guides stay as
  historical reference.
- **Typed-Flow surface stays stable before 1.0.** Keep `Flow`/`FlowStage` names
  and semantics stable and keep recipes accepting `Flow | FlowStage`. New
  capabilities should arrive as additive options/subclasses (`ToolLoop` hooks,
  recipes, providers) rather than a parallel agent façade.
- **Trace & contracts UX as first-class surfaces.** Trace spans carry stages,
  step runs, typed outputs/writes, tool-policy decisions and nested knowledge
  operations; the trace dashboard has compact run stat tiles, usage/error
  rollups and filters, HITL inbox/linking, artifact history (collapsed card +
  history modal), run comparison, bulk export/delete and lean session timelines.
  The contracts page stays dark-first with node/stage metadata; further polish
  remains additive.
- **Tool-loop and provider surface completed in 0.44–0.46.** The core has the
  class-first `ToolLoop` with typed `ToolLoopEvent`s (streaming deltas,
  reasoning, observations folded, final answer), compact model-facing
  `ToolOutput`/`ObservationStore` recipes, deferred tool groups and catalogs,
  visibility/concurrency metadata, declarative `ToolPolicy` with audit
  decisions, and native tool calling across OpenAI-compatible, Anthropic and
  Gemini providers (with reasoning kept separate and native structured output).
- **Keep the example set small and real.** Flagship walkthroughs remain
  `examples/support` (typed Flow, tools, HITL, trace) and
  `examples/fintech_audit` (computed answer, citations, replay). Other examples
  stay reference demos rather than a maintained catalogue.
- **MCP/A2A/durability hardening.** The MCP client has a persistent `MCPClient`
  lifecycle (cached/refreshable tools, reconnect `attach`, namespacing,
  resources/prompts); `create_mcp_server(..., tracing=...)` traces server tool
  calls as standalone runs, and multiple `create_trace_router` dashboards can
  share one store with distinct columns/scopes and `dashboard_id=` UI
  preferences. A2A and A2A/MCP routers stay covered by protocol fixtures;
  PostgreSQL stores default to the `reactifact` schema with a legacy-table
  guard and migration note. Keep crash-resume storage and fixtures current as
  the Flow runtime evolves.

## Next

- **0.46 — extraction receipts and calibration (released 2026-12-26).**
  Provider parity, typed loop events, `ObservationStore`, trace-to-test, MCP
  lifecycle, `ToolPolicy`, the PostgreSQL `reactifact` schema default, join
  ambiguity guards (`AmbiguousJoinError`/`LatestBy`), typed pre-commit
  expectations (`Expectation`/`ExpectationManifest`, BLOCK/FLAG) and the
  capture/calibration boundary without claiming semantic truth:
  `SourceCapture`/`CaptureStore`/`verify_capture_bytes`/`verify_extraction`,
  `Attestation` signals, replay-state guards and provenance, `FixtureManifest`/
  `calibrate_extractor`, audit hash/canonicalization fields, frozen
  `reactifact.legacy.canonical_json_v1` and support-example audit receipts.
- **0.47 — article follow-up line (released 2026-12-30, additive).** This line
  closes the receipt/replay/expectation/effect/warehouse and operational
  follow-ups named in the 0.46 writing. **Status: released as 0.47.0
  (additive; no migration guide required).**
  - **Audit and approval hardening.** Public API snapshot/version checks and
    API-stability docs; determinism, scheduler and execution-model contract
    tests; `code_version`/`code_version_dirty` default from `git describe`
    (env override wins); `ApprovalReasonCode` beside `UNVERIFIABLE` approvals;
    proactive pending-approval `stale`/`expired` surfacing; namespaced replay
    drift `reason_code` registry (write-strict, read-tolerant, deprecatable,
    exportable); widened frozen canonicalization vectors; `docs/en/claims.md`
    claim-to-test map.
  - **Fixture protocol hardening.** `FixtureAnchor` (`frozen_at`,
    `published_ref`, `witnessed_by`), falsifiable scope validation,
    `FixtureManifest.protocol_warnings()`, and separate fixture/extractor
    authorship on `CalibrationReport`; unanchored manifests remain visibly
    unanchored. The external legacy golden fixture has a directory/manifest
    one-to-one parity gate with a manifest-driven legacy module path.
  - **Expectation extensions and consumer safety.** `AggregateExpectation`/
    `AggregateOp` for cross-artifact predicates, versioned
    `ExpectationRegistry`, `ExpectationGuardrail` composition with
    `GuardrailPolicy`; static `flow.validate()` `unwaived` check for consumers
    of `FLAG` expectations that do not read `ExpectationResult`; explicit
    `ExpectationWaiver` records visible in `describe()`/validation/trace with
    `waiver_expired` diagnostics, append-only renewals, and per-expectation
    `severity`/`warn_until` promotion. Expectations carry optional `owner`;
    `artifact_type` accepts a model class or string and stores the display
    name plus canonical `artifact_type_id` (`type_id_of`, registered aliases,
    legacy name-only matching and digest compatibility preserved);
    `warn_until` expiry emits `expectation_stage_promoted` even with zero
    violations (warning-level notice, effective gate stays `error`) and
    `flow.acknowledge_stage_promotion(...)` records config/deadline-bound
    `ExpectationStageAck` records with expiry or explicit indefinite;
    `flow.describe()` exposes expectation stage rows, manifest hash and
    acknowledgments.
  - **Waiver renewal policy and expectation dashboard.** `ExpectationWaiverPolicy`
    on `Flow(...)` tracks consecutive same-actor waiver renewals:
    `waiver_self_renewal_repeated` warning at `max_self_renewals` and optional
    `require_distinct_after` gate rejecting the next same-actor renewal with
    `WaiverPolicyViolation` / `waiver_distinct_approver_required`; a different
    actor resets the streak, threshold crossings are visible in validation and
    `describe()`. `/contracts` renders an **Expectations** dashboard section
    (manifest hash, waiver policy, stages/owners/deadlines, waivers with
    streaks, acknowledgments); `/api/contracts` and Markdown expose the same
    data. Validation JSON (`stage_ack_summary`) and contracts JSON/HTML/Markdown
    (`expectation_stage_ack_summary`) expose one derived acknowledgment summary
    (`total`/`active`/`expired`/`indefinite`/`active_expiring`, with
    `active = indefinite + active_expiring`).
  - **Stage-ack review view.** Contracts payload schema v2 requires
    `schema_version` and `review_view` (`mode` live/as_of, echoed `clock`/
    `generated_at`/`as_of`, optional `review_within_seconds`); opt-in
    `as_of`/`review_within` renders a read-only historical view with
    `expiring_soon` shared by HTML/JSON/Markdown/CLI, while legacy payloads
    remain readable as `unknown`/legacy via `review_view_from_payload(...)`
    (never implicitly live; strict consumers may reject).
  - **Explicit quarantine/taint.** `ExpectationAction.QUARANTINE` records a
    `QuarantineMarker` without retroactive undo; `quarantine_policy="skip"`/
    `"propagate"` controls consumers; `record_quarantine_compensation` records
    explicit compensating actions as new artifacts.
  - **Quarantine queue and bounded retention.** `QuarantineDisposition`
    (`acknowledged`/`compensated`/`released`/`expired`) +
    `record_quarantine_disposition` record explicit claim/resolution;
    `quarantine_queue` lists unresolved markers (propagated optional) and legacy
    compensation records count as resolved. Quarantine has no automatic TTL;
    `prune_quarantine` is an explicit deterministic admin helper (`now`,
    dry-run, digest, protected ids) that erases aged payloads through
    `Context.erase` + `Tombstone`, keeps markers/dispositions by default,
    refuses unresolved/protected/missing entries unless
    `QuarantineRetentionPolicy(unresolved="expire")`, and leaves forks/external
    copies to the caller. `QuarantineDispositionKind`/`QuarantineQueueStatus`
    are `StrEnum`s, `QuarantineMarker.owner` propagates `Expectation.owner`
    (including propagated/aggregate markers), and `quarantine_queue_entries`
    returns typed owner/status/age rows.
  - **Quarantine review surface.** Trace stores project marker/disposition
    writes into `quarantine_items` (SQLite/Postgres); `/hitl` gains a
    **Quarantine queue** tab (`/hitl?tab=quarantine`, alias `/quarantine`) with
    owner/status/age filters and a disposition form backed by
    `GET /api/quarantine` + `POST /api/quarantine/disposition`, while
    `reactifact quarantine <traces.db>` mirrors the queue as table/JSON with
    `--disposition` and `--fail-on-open` CI gate. Dashboard dispositions update
    the review projection; `record_quarantine_disposition(...)` stays the
    canonical in-process Context helper.
  - **Provenance relation registry and validation.** `RelationSpec` +
    `register_relation(...)` (description, `include_in_audit`, aliases) with
    `RelationRef` accepted across `Linked`, node provenance, `connect`,
    `Context`/`Effects`/`Patch` links and recipe relations; string storage stays
    read-tolerant. `flow.validate()` warns `unregistered_relation` for unknown
    names (strict compile errors), dynamic links record a trace decision, and
    `build_report()` follows core + registered audit relations by default.
  - **Business-key effect ledger helpers.** `EffectLedger` reference SQLite
    implementation plus `POSTGRES_LEDGER_DDL`: immutable intent per
    `(order_id, kind)`, separate attempts, `refund:{order_id}` default keys,
    short retryable lock timeouts, deterministic pending reconciliation, and
    pruning by DB time with protected keys, open-row refusals, caps and a
    dry-run digest independent of trace retention.
  - **PostgreSQL effect-ledger adapter and migrations.** `PostgresEffectLedger`
    (psycopg, optional `pg` extra, default `reactifact` schema) mirrors the
    synchronous `EffectLedger` API with transaction-local `lock_timeout` and
    `pg_advisory_xact_lock(hashtext('kind:order_id'))` business-key locks.
    `POSTGRES_LEDGER_MIGRATIONS` / `apply_postgres_ledger_migrations(cursor,
    schema=...)` guard the schema, adopt pre-release tables idempotently and
    record applied versions in `effect_ledger_migrations`;
    `postgres_ledger_ddl(schema=...)` returns schema-qualified DDL for external
    migration tools.
  - **Outbox + ledger dispatcher.** `LedgerOutboxDispatcher(ledger, execute)` is
    an optional production companion to the core outbox: it maps
    `PendingAction`s to ledger intents by `order_id`/kind, records attempts,
    settles succeeded effects, leaves failed attempts pending for retry or
    reconciliation and skips redelivered actions whose ledger intent already
    succeeded; terminal failed intents are not re-sent (extended with unknown
    outcomes/receipts in 0.48 below). Outbox itself remains dependency-free
    and usable without the ledger.
  - **Warehouse/table snapshot capture.** `TableSnapshot`, `WarehouseSource`,
    `TableRead`, `build_table_snapshot` and `verify_table_snapshot` keep
    semantic (`query_sha256`), content (`result_sha256`), temporal
    (`snapshot_id`/`as_of`) and environment identity separate; optional raw
    result archive in `CaptureStore`; verdicts `match`/`drift`/`unverifiable`/
    `same_extraction_newer_engine`/`environment_drift`; `AuditReport` renders
    pinned snapshots.
  - **Runtime and trace overhead.** Sync `Application.run()`/`run_context()`
    reuse a per-application event loop (flushed/closed with the app);
    `CompiledNode` precomputes parameter/service/wake metadata; `Context` keeps
    an ordered per-type artifact index; memory knowledge search caches norms
    and uses `math.sumprod` when available; background tracer queues survive
    across sync runs and flush on close/aclose.
  - **ToolPolicy → HITL bridge.** `ToolUseHITL(tool_policy=...)` and
    `create_tool_agent(..., hitl=True, tool_policy=...)` route declarative
    policy decisions into the HITL gate: `approve` creates a
    `PendingQuestion(kind=approve)` with policy code/reason in `notes` (human
    approval resumes and runs the call), `deny` returns a model-facing blocked
    observation, `allow` runs the call (including destructive tools the policy
    explicitly allows), and every evaluation records a `tool_policy` trace
    decision. `tool_policy` is rejected with `hitl=False`.
  - **Token-aware context budgeting and compaction.** `add_token_budget_compactor`
    folds reactive/chat messages into a digest once the estimated token cost of
    the digest + raw window exceeds `max_tokens`; `ChatMemory(max_tokens=...)`
    selects it; `TokenBudgetHistoryCompactor` / `ToolLoop(history_max_tokens=,
    history_token_counter=, history_keep_recent=, history_summarize=)` bounds
    the whole OpenAI-format transcript while keeping assistant tool-call/tool
    groups intact; `ObservationStoreCompactor(max_tokens=)` caps inline tool
    observations; `HeuristicTokenCounter`/`TokenCounter` and
    `history_tokens`/`message_tokens`/`truncate_to_tokens` are the measurement
    seam.
  - **Shared PostgreSQL pool and lifecycle.** Public `PostgresPool`
    (`reactifact.postgres`; lazy per-loop pooling, `connection()`/`acquire()`,
    `ping()`, `aclose()`) can be passed via `pool=` to `PostgresStore` and
    `PostgreSQLKVBackend`; borrowed pools stay open on store close. Trace/KV
    queue filters share one projection builder (`build_hitl_queue_query`,
    `build_quarantine_queue_query`, payload decoders), `tracing/postgres.py`
    passes strict mypy (no `ignore-errors`), and the opt-in Postgres CI job runs
    a real-database conformance/parity suite (`TEST_PG_DSN`).
  - **Trace-to-test ergonomics.** `scenario_from_trace` accepts seed type
    filters, recursive `redact_fields`, `max_string_chars`, exports
    `written_types`, and `verify(golden=..., update_golden=...)` preserves
    recorded seed artifact ids for stable context hashes; the
    `reactifact scenario --from-trace` CLI mirrors filters/redaction/request
    JSON; `ScenarioLab.run`/`from_trace` accept `Artifact` seeds.
  - **Attestation, source and warehouse adapters.** `HmacAttestationVerifier`
    (stdlib HMAC-SHA256 `sign`/`verify` with key ids) and
    `HttpAttestationVerifier` (external endpoint, fail-closed); `JSONSource`
    and `SQLiteSource`; live `SQLiteWarehouseSource` and
    `PostgresWarehouseSource` implementing `WarehouseSource`.
  - **Catalog and concurrency polish.** `ToolPacing` (`max_concurrent`,
    `ToolRateLimit` global/per-tool token buckets, per-tool
    `CircuitBreakerPolicy` returning typed `CIRCUIT_OPEN` observations) wired
    into `ToolLoop(tool_pacing=...)`; catalog search records include
    `parallel_safe`, `has_concurrency_key` and `timeout`.
  - **Provider token-counter adapters.** `reactifact.token_counters` adds
    `CachingTokenCounter`, `TiktokenTokenCounter` (optional `tiktoken` lazy
    encoder), `AnthropicTokenCounter`, `GeminiTokenCounter`, generic
    `HttpTokenCounter` and unified `TokenCountError`; all plug into existing
    `TokenCounter` seams with caching/fallback controls.
  - **Live trace UX and multi-run compare.** `TraceEvent`/`TraceEventBus` +
    store `subscribe()` + SSE `GET /api/events` drive live dashboard updates
    with polling fallback; traces list has `Group by`
    (`HITL`/`flat`/`session`/`branch tree`) with aggregate headers and
    **Compare selected** for 2–8 runs (`/traces/compare`, `GET
    /api/traces/compare`, `diff_traces_many`, first divergence); run detail
    keeps view/search/quick-filter in the URL and compares with the previous
    run in the session.
  - **Flow wiring sugar.** `flow.chain(source, *steps)` and
    `flow.fanout(source, *steps)` (plus stage variants) auto-wire a linear typed
    sequence or independent branches from callables or pre-mounted
    `NodeHandle`s (extra inputs/options stay on the handle); ambiguous/missing
    matches raise `TypeError` with authoring rollback, while links remain
    reactive `created` wiring. Trace/contracts P0 polish adds scenario export,
    waterfall controls, contracts snapshot/diff and live-update banners;
    composable observability surfaces ship via
    `create_observability_router`/`mount_observability`.
- **0.48 — outbox outcome contract (in progress, breaking before 1.0).**
  Core outbox distinguishes delivered, proven `failed` and `unknown` external
  outcomes via `DispatchOutcome` / `DispatchFailedError` /
  `DispatchUnknownError`; unclassified exceptions become `unknown`. `unknown`
  actions are never auto-drained or retried and require explicit
  `Context.resolve_action(...)`; `retry_action` remains for proven failures.
  `PendingAction.receipt` retains an optional provider receipt with the
  original `idempotency_key`. `EffectAttempt`/`LedgerOutboxDispatcher` mirror
  the outcome states and receipts (`0002_attempt_outcomes` migration for
  PostgreSQL; SQLite adopts the column). See
  [migration 0.48](en/migration-0.48.md) and ADR 0010.
- **Remaining 0.47+ additive line.** Still open: further trace UX polish,
  broader connector breadth for niche systems, and the 1.0 API freeze. Durable
  execution and a distributed runner stay deferred (post-1.0 or a separate
  optional package). Any unavoidable breaking change gets a migration guide and
  CHANGELOG entry (0.48 outbox outcomes is one); otherwise the aim is additive
  work before 1.0.
- **Source/connector breadth.** JSON files, keyword search over SQLite tables
  and live SQLite/PostgreSQL warehouse capture adapters shipped; additional
  direct-API/connector implementations can still be added without changing the
  small `Source` protocol.
- **1.0 API freeze.** Commit to SemVer 1.x with three tiers:
  - **Core** (frozen hardest): `Context`, `Artifact`, `Flow`, `FlowStage`,
    `Stage`, `NodeHandle`, `Port`, `Effects`, `Patch`, `Application`,
    `RuntimeResources`, `Source`, `Tool`, `Injected`/`Unscoped`, `Patch`
    operations, provenance, HITL/outbox (including `PendingAction` outcomes
    and `DispatchOutcome`/errors), `RunConfig`/`Budget`. Config surface on core
    objects (`context_builder`, `verification_threshold`) is core too.
  - **In the box** (stable, evolves faster): `ScenarioLab`/golden/pytest
    plugin, `Tracer`/`TraceStore`/dashboard/exporters, providers, recipes,
    eval/datasets/judges, knowledge ingestion/retrieval, masking, guardrails,
    authz/quota, MCP, A2A, web/chat adapters, `ToolLoop`/`ToolPolicy`.
  - **Recipes** (`reactifact.recipes`): explicitly the fastest-growing layer
    post-1.0; new builders/options must remain additive.
- **Post-1.0 additive work:** richer contract/trace export formats, optional
  deployment adapters, and deeper stage/visual grouping options once the core
  graph surface is frozen.

## Non-goals (for now)

- **No managed hosting / SaaS platform.** reactifact is a library; there is no
  hosted execution or non-engineer UI platform planned.
- **No large pre-built agent/tool marketplace.** `Source` and MCP abstractions
  stay small and composable.
- **No `Agent` façade** layered over `Flow`/`create_tool_agent`/`ToolLoop`; the
  named primitives are the public surface.
- **No distributed worker-pool runtime before 1.0.** The contract is
  single-process with durable sessions and an optional outbox dispatcher;
  scale-out and durable execution belong in a later release or separate
  optional package.
- **No revival of the legacy authoring layer.** Do not reintroduce
  `Pipeline`/`BaseNode`/`Step`/`Group` compatibility into core. Compatibility
  lives only in migration guides and historical fixtures.

## Contributing to the direction

Roadmap changes and feature discussion happen in
[GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions), not
silently in code. If something here looks wrong or missing, open one.
