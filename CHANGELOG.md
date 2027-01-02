# Changelog

All notable changes to **reactifact** are documented here as releases are cut.
Format follows [Keep a Changelog](https://keepachangelog.com/); versioning is
[SemVer](https://semver.org/) with `rc` marks for pre-releases.

## [Unreleased]

### Added

- **Reliability proof example and README refresh.** `examples/reliability_proof.py`
  runs three offline proofs (provenance + deterministic replay, outbox
  redelivery skipping a settled ledger effect, trace → redacted regression
  scenario); README now leads with the failure/receipt story, a capability
  table and runnable proof commands.
- **Fork-and-diff example and docs.** `examples/fork_and_diff.py` forks a
  checkpoint, changes a style artifact, and structurally diffs the two forks
  without re-running the shared prefix; docs add the control-flow guide
  (`Command`/`Send`/stage re-entry equivalents) and an ActiveGraph comparison.
- **Outbox outcome contract.** Core outbox distinguishes delivered, proven
  failed and unknown external outcomes: `DispatchOutcome` with
  `delivered`/`failed`/`unknown`, `DispatchFailedError`,
  `DispatchUnknownError`, `PendingAction.status == "unknown"`, and
  `PendingAction.receipt`. `Context` adds `mark_unknown` and
  `resolve_action`; `retry_action` refuses unknown actions. `replay_summary`
  adds `unknown_actions`. `EffectAttempt` records `unknown` attempts and
  receipts, PostgreSQL ledger migration `0002_attempt_outcomes` adds
  `receipt_json` (SQLite adopts the column), and `LedgerOutboxDispatcher`
  mirrors the outcome vocabulary. Docs: ADR-0010, migration 0.48, durability,
  patterns, recipes, API and claims.

### Changed

- Unclassified dispatcher exceptions are recorded as `unknown` (with the
  original exception still propagated) instead of `failed`; `unknown` actions
  are not auto-drained or retried and must be reconciled with
  `Context.resolve_action(...)`. Return `DispatchOutcome.failed(...)` for a
  proven non-effect and `DispatchOutcome.delivered(receipt=...)` for success.
- `LedgerOutboxDispatcher` records proven failures as failed attempts, unknown
  outcomes/exceptions as unknown attempts (intent stays `pending`), retains
  receipts, and returns a failed `DispatchOutcome` for a terminal failed intent
  instead of raising a bare `RuntimeError`.

### Breaking

- Dispatchers that raise on expected local failures now produce an `unknown`
  action instead of `failed`, and `retry_action()` raises on `unknown`. See
  [migration 0.48](docs/en/migration-0.48.md).

## [0.47.0] — 2026-12-30

### Added

- **Flow wiring sugar.** `flow.chain(source, *steps)` /
  `FlowStage.chain(source, *steps)` mount a linear typed sequence, returning the
  last `NodeHandle`; `flow.fanout(source, *steps)` /
  `FlowStage.fanout(source, *steps)` mount independent consumers of one source
  and return ordered handles. Both accept callables or pre-mounted
  `NodeHandle`s (for extra inputs/options), auto-bind each step's single
  compatible unbound parameter, raise `TypeError` with authoring rollback on
  ambiguous/missing matches, and keep normal reactive `created` semantics.
- **CI hardening.** The PostgreSQL legacy-table guard now applies only when
  targeting the default `reactifact` schema, so explicit custom schemas are not
  blocked by tables in the connection's current schema. The public API snapshot
  pins enum classes by member names instead of interpreter-dependent
  `inspect.signature` output (fixing Python 3.11 vs 3.12+).
- **Trace/contracts P0 polish.** Run detail exports a `TraceScenario` JSON via
  `GET /api/traces/{id}/scenario` (seed types, redaction, max string chars) and
  adds Waterfall controls for first error / slowest span / critical path +
  zoom; traces-list live updates show a pending-updates banner and preserve
  scroll while run detail preserves open details/scroll. Contracts keeps
  `?q=`/`?view=` + anchors in the URL, adds Snapshot/Diff snapshot modal
  (`GET /api/contracts/snapshot`, `POST /api/contracts/diff`), Expectations
  filters/sorting/review controls, and `traces?agent=…` cross-links.
- **Composable observability surfaces.** `reactifact.web` exports
  `create_observability_router` / `mount_observability` to mount traces,
  contracts, metrics, online eval and knowledge under one shared prefix/auth
  with automatic trace↔contracts links only when both surfaces are present;
  standalone trace/contracts routers omit cross-links by default
  (`contracts_url=`/`traces_url=` opt in). Examples and the FastAPI template
  use the helper; contracts gain snapshot/diff endpoints and expectation
  filters/review controls.
- **Provider-aware token counters.** `reactifact.token_counters` adds
  `CachingTokenCounter` (LRU memoization by sha256), `TiktokenTokenCounter`
  (optional `tiktoken`, lazy encoder), `AnthropicTokenCounter`
  (`/v1/messages/count_tokens`), `GeminiTokenCounter`
  (`models/{model}:countTokens`), generic `HttpTokenCounter`, and
  `TokenCountError`. Endpoint adapters cache counts, accept `transport=` for
  hermetic tests and can fall back to an explicit `fallback=` counter.
- **Live trace UX and multi-run compare.** Trace stores publish change events
  (`TraceEvent`/`TraceEventBus`, `subscribe()`), `GET /api/events` streams them
  as SSE with cursors/scope/session/Last-Event-ID filtering, and dashboards
  switch to live updates with polling fallback. The traces list gains a
  `Group by` selector (`HITL ladder`/`flat`/`session`/`branch tree` with
  aggregate group headers) and **Compare selected** (2–8 runs) opening
  `/traces/compare` backed by `GET /api/traces/compare?ids=…&baseline=…`
  (`diff_traces_many`: metrics/agents/pairwise artifact content and LLM diffs,
  first divergence). Run detail persists Tree/Waterfall + search/quick-filter
  in the URL, offers compare-previous-run-in-session, and live-refreshes.

- **Token-aware context budgeting and compaction.** `add_token_budget_compactor`
  folds reactive/chat messages into a digest only when the estimated token cost
  of the digest plus raw window exceeds `max_tokens` (soft cap, newest messages
  kept); `ChatMemory(max_tokens=..., token_counter=...)` selects it.
  `TokenBudgetHistoryCompactor` + `ToolLoop(history_max_tokens=,
  history_token_counter=, history_keep_recent=, history_summarize=)` bounds the
  whole OpenAI-format transcript, folding older message/tool-call groups into
  one summary while preserving tool-call/tool-response pairs;
  `ObservationStoreCompactor(..., max_tokens=)` caps inline observations.
  Exports `TokenCounter`/`HeuristicTokenCounter`, `history_tokens`,
  `message_tokens`, `truncate_to_tokens`.
- **Shared PostgreSQL pool, lifecycle and conformance.** Public
  `PostgresPool` (`reactifact.postgres`) lazily pools async psycopg connections
  per event loop (`connection()`/`acquire()`, `ping()`, `aclose()`), accepted
  via `pool=` by `PostgresStore` and `PostgreSQLKVBackend` (borrowed pools stay
  open; `PostgreSQLKVBackend`/`PgVectorIndex` gain async context managers).
  HITL/quarantine queue filters, stats and payload decoding are shared between
  SQLite and Postgres; `tracing/postgres.py` now passes strict mypy without an
  `ignore-errors` header; real-PG conformance/parity tests run in the Postgres
  CI job.
- **Trace-to-test ergonomics.** `scenario_from_trace` gains
  `include_seed_types`/`exclude_seed_types`, recursive `redact_fields`,
  `max_string_chars`, and exports `written_types`; `TraceScenario.verify`
  checks written types, preserves recorded seed artifact ids (stable
  `context_hash`/goldens), and accepts `golden=`/`update_golden=`.
  `ScenarioLab.run`/`from_trace` accept `Artifact` seeds and forward scenario
  options; `reactifact scenario --from-trace` adds `--seed-type`,
  `--exclude-seed-type`, `--redact-field`, `--max-string-chars` and
  `--request-json`.
- **Attestation, source and warehouse adapters.** `HmacAttestationVerifier`
  (stdlib HMAC-SHA256 `sign`/`verify`, key-id rotation) and
  `HttpAttestationVerifier` (external endpoint, fail-closed, injectable
  transport); `JSONSource` (parsed JSON + raw-byte capture) and `SQLiteSource`
  (keyword search over configured text columns, row-dict resolution); live
  `SQLiteWarehouseSource` and `PostgresWarehouseSource` implementing
  `WarehouseSource` with engine/snapshot identity.
- **Tool pacing and catalog metadata.** `ToolPacing` with global
  `max_concurrent`, `ToolRateLimit` token buckets, per-tool limits and a
  per-tool `CircuitBreakerPolicy` (`CIRCUIT_OPEN` typed observations, half-open
  recovery) is wired into `ToolLoop(tool_pacing=...)`; catalog search records
  add `parallel_safe`, `has_concurrency_key` and `timeout`.

- **HITL bridge for declarative tool policies.** `ToolUseHITL(..., tool_policy=...)`
  and `create_tool_agent(..., hitl=True, tool_policy=...)` bridge `ToolPolicy`
  decisions into reactive HITL flows: `approve` creates a
  `PendingQuestion(kind="approve")` with the policy code/reason in `notes`
  (`policy`, `policy_action`, `policy_code`, `policy_reason`) and question
  text, and human approval resumes and runs the call; `deny` returns a
  model-facing blocked `Observation` without executing the tool; `allow` runs
  the call, including destructive tools the policy explicitly allows. Every
  evaluation records a `tool_policy` trace decision (`tool`, `call_id`,
  `action`, `code`, `policy`, `query_id`, `step`). `tool_policy` requires
  `hitl=True`; `approval_schema` and `max_approvals` apply to policy approval
  questions too.
- **Stage-ack review view and contracts schema v2.** Contracts payloads now
  carry `schema_version: 2` and a required `review_view` (`mode` `live`/`as_of`,
  `clock` `server`/`explicit`, `historical`, `legacy`, `as_of`, `generated_at`,
  optional `review_within_seconds`). `/contracts`, `/api/contracts`,
  `/contracts.md` and `reactifact contracts --as-of ... --review-within ...`
  support an opt-in read-only historical view with explicit `as_of` and
  `expiring_soon` ack IDs/count shared across HTML/JSON/Markdown/CLI.
  `review_view_from_payload(...)` reads legacy payloads as `unknown`/legacy
  (never implicitly live), with `strict=True` available for consumers that
  require schema v2; `parse_as_of`/`parse_review_within` validate explicit
  timestamps and durations.
- **Typed HITL answers: validation and `Chat.respond`.** `validate_answer(schema,
  answer)` and `AnswerValidationError` (both re-exported from `reactifact`)
  validate a human answer against `PendingQuestion.resolution_schema` with the
  dependency-free JSON Schema validator before resume: no schema keeps
  free-text answers, a `Human[T]` schema requires an object and reports
  field-level errors. `Chat.respond` / `Chat.respond_stream` (and the
  `Chat.test_client()` wrappers) resume a pending question with a validated
  mapping/model and run the next turn: invalid answers raise
  `AnswerValidationError`, an unknown question `LookupError`, and an
  already-answered one `ChatConfigError` without mutating the session.
  `create_chat_router` adds `POST /chat/answer` under its prefix (default
  `/api/chat/answer`; `ChatRoutes.answer` moves or disables it) returning `422`
  (`{"detail": {"errors": [...]}}`), `404` and `409` respectively.
- **Typed approval forms for destructive tools.** `ToolUseHITL(...,
  approval_schema=Model|schema)` and `create_tool_agent(...,
  hitl=True, approval_schema=...)` attach `resolution_schema` to
  destructive-tool approval questions; a typed answer must include a boolean
  `approved` field for `PendingQuestion.approved()` to run the tool. The devops
  example uses a `RestartApproval` form on `kubectl_restart` and renders it in
  the existing chat UI through `POST /api/chat/answer`.
- **Audit and approval hardening from the 0.47 line.** Public API snapshot
  (`tests/fixtures/public_api.json`, `docs/en/api-stability.md`) and version
  consistency checks; typed-Flow determinism/scheduler/execution-model contract
  tests; `code_version`/`code_version_dirty` default from `git describe` with
  env override; `ApprovalReasonCode` registry beside `UNVERIFIABLE` approvals;
  proactive `stale`/`expired` pending-approval surfacing; namespaced replay
  drift `reason_code` registry with write-strict/read-tolerant classification
  and export; widened frozen `canonical-json-v1` vectors stored in an external
  schema-versioned fixture manifest with `file_sha256`/`canonical_sha256`; and
  the `docs/en/claims.md` claim-to-test map.
- **Waiver renewal policy and expectation dashboard.** `ExpectationWaiverPolicy`
  on `Flow(...)` tracks consecutive same-actor waiver renewals:
  `waiver_self_renewal_repeated` warning (`max_self_renewals`) and optional
  `require_distinct_after` gate rejecting the next same-actor renewal with
  `WaiverPolicyViolation` / `waiver_distinct_approver_required`; a different
  actor resets the streak. `/contracts` now renders an **Expectations**
  dashboard section (manifest hash, policy, stages, owners/deadlines, waivers
  with streaks, acknowledgments); `/api/contracts` and Markdown include the
  same fields.
- **Provenance relation registry and validation.** `RelationSpec` +
  `register_relation(...)` registers custom provenance edges with description,
  `include_in_audit` and aliases; `RelationRef = RelationName | RelationSpec |
  str` is accepted by `Linked`, `flow.node(provenance=...)`,
  `connect(relate=...)`, `Context.link`, `Effects.link`, `Patch.link` and recipe
  `relation=` while storage stays string-keyed. `flow.validate()` emits
  `unregistered_relation` warnings for unknown relations (errors under
  `compile(strict=True)`), dynamic links record an `unregistered_relation`
  trace decision, `build_report()` follows core + registered audit relations by
  default, and old persisted contexts remain read-tolerant.
- **Expectations package split.** `reactifact.expectations` is now a package
  split into internal submodules (`models`, `evaluation`, `waivers`, `stages`,
  `quarantine`); existing imports from `reactifact.expectations` and the root
  `reactifact` namespace stay unchanged.
- **Fixture protocol hardening.** `FixtureAnchor` records witnessed
  `frozen_at`/`published_ref`/`witnessed_by`; `FixtureManifest` rejects vague
  scope strings and exposes protocol warnings; `CalibrationReport` separates
  `fixture_authored_by` from `extractor_author` and surfaces anchor/protocol
  warnings without pretending an unanchored manifest was witnessed.
- **Expectation extensions and consumer safety.** `AggregateExpectation` /
  `AggregateOp` evaluate cross-artifact predicates (`count`, `sum`, `min`,
  `max`, `mean`, `all`, `any`, `distinct_count`) pre-commit; versioned
  `ExpectationRegistry` pins `(id, version)` definitions and builds manifests;
  `ExpectationManifest` keeps 0.46 digests when no aggregates exist;
  `flow.validate()` warns `unwaived` when a consumer of a `FLAG` expectation
  does not read `ExpectationResult`; explicit `ExpectationWaiver` records
  (`reason`, `actor`, `expires_at` or explicit indefinite, renewals append)
  surface in `describe()`, validation reports and trace decisions; expired
  waivers report `waiver_expired`; per-expectation `severity` and `warn_until`
  control the gate severity. `Expectation.artifact_type` and
  `AggregateExpectation.artifact_type` accept a Pydantic model class or string:
  the manifest/receipt keeps the display name plus canonical
  `artifact_type_id = type_id_of(model)` (registered stable `type_id` or
  qualified name), matches `Artifact.data_type`, resolves registered
  aliases/renames, and still honors legacy name-only strings and 0.46 manifest
  digests. Expectations also carry optional `owner`;
  `flow.validate()` reports `expectation_stage_promoted` (a warning-level
  notification even with zero violations) once `warn_until` passes, while the
  effective gate remains `error`; `flow.acknowledge_stage_promotion(...)`
  appends a config/deadline-bound `ExpectationStageAck` (reason/actor/expiry or
  explicit indefinite) that suppresses only the notice, not the gate, and
  `flow.describe()` exposes expectation stages and acks.
- **Explicit quarantine/taint.** `ExpectationAction.QUARANTINE` commits the
  produced artifact with a typed `QuarantineMarker` (never retroactive undo);
  consumers opt in with `quarantine_policy="skip"` or `"propagate"` (default
  `"ignore"`); `quarantine_markers`/`is_quarantined` inspect markers and
  `record_quarantine_compensation` records an explicit compensation artifact.
  `ExpectationGuardrail` composes an expectation with `GuardrailPolicy`.
- **Business-key effect ledger recipe.** `EffectLedger` (SQLite reference with
  `POSTGRES_LEDGER_DDL`) stores one immutable intent per `(order_id, kind)` and
  separate attempts, defaults `refund:{order_id}` keys, uses short retryable
  lock timeouts, deterministically reconciles pending rows, and prunes by DB
  time with protected keys, open-row refusals, per-run caps and a dry-run
  digest.
- **PostgreSQL effect-ledger adapter and migration helpers.** `PostgresEffectLedger`
  (legacy `pg` extra / psycopg imported lazily, default `reactifact` schema)
  mirrors the synchronous `EffectLedger` API with transaction-local
  `lock_timeout` and `pg_advisory_xact_lock(hashtext('kind:order_id'))`
  business-key locks. `POSTGRES_LEDGER_MIGRATIONS` and
  `apply_postgres_ledger_migrations(cursor, schema=...)` create/guard the
  schema, adopt pre-release tables from `POSTGRES_LEDGER_DDL` idempotently and
  record versions in `effect_ledger_migrations`;
  `postgres_ledger_ddl(schema=...)` returns schema-qualified DDL for external
  migration tools, and `PostgresEffectLedger.apply_migrations()` runs on the
  ledger connection.
- **Quarantine dispositions, queue and bounded retention.**
  `QuarantineDisposition` (`acknowledged`/`compensated`/`released`/`expired`),
  `record_quarantine_disposition(...)`, `quarantine_dispositions(...)` and
  `quarantine_queue(context, include_propagated=True)` make unclaimed markers
  visible and give them explicit append-only resolution (legacy
  `record_quarantine_compensation` also resolves). Quarantine still has no
  automatic TTL; `QuarantineRetentionPolicy(max_age_days=...,
  unresolved="refuse"|"expire", keep_markers=True, absolute_limit=...,
  max_fraction=...)` plus `prune_quarantine(context, policy=..., now=...,
  dry_run=True, protected_ids=...)` is an explicit deterministic admin helper
  returning `QuarantinePruneReport` (`as_of`/`cutoff`, selected/refused entries,
  digest, `erased_count`): default `unresolved="refuse"` protects unresolved,
  protected, missing-payload and blocked groups; payloads erase via
  `Context.erase` with a `Tombstone`; markers/dispositions stay by default;
  explicit `unresolved="expire"` expires old unclaimed payloads with an
  `expired` disposition. The caller persists the Context and owns forks/external
  copies.
- **Quarantine review queue surface.** `QuarantineMarker.owner` propagates
  `Expectation.owner` (including propagated/aggregate markers);
  `QuarantineDispositionKind` and `QuarantineQueueStatus` are `StrEnum`s, and
  `quarantine_queue_entries(...)` returns typed rows with owner/status/age and
  disposition details. Trace stores project `QuarantineMarker` /
  `QuarantineDisposition` / `QuarantineCompensation` writes into a SQLite and
  Postgres `quarantine_items` review ledger; `/hitl` gains a **Quarantine
  queue** tab (`/hitl?tab=quarantine`, alias `/quarantine`) with owner/status/
  age/session filters and disposition form, backed by `GET /api/quarantine` and
  `POST /api/quarantine/disposition`. `reactifact quarantine <traces.db>` prints
  table/JSON (or `--dsn`), records `--disposition`, and supports
  `--fail-on-open` as a CI gate; dashboard/CLI dispositions update the review
  projection while `record_quarantine_disposition(...)` remains the canonical
  in-process Context helper.
- **Examples for the 0.47 surfaces.** `examples/devops` passes
  `DefaultToolPolicy()` to its HITL tool agents (policy metadata on approval
  questions + `tool_policy` trace decisions); `examples/outbox/ledger.py`
  demonstrates `LedgerOutboxDispatcher` with `EffectLedger` (happy path,
  provider failure→retry, settled-intent redelivery); `examples/support`
  opts into `PostgresEffectLedger` via `SUPPORT_LEDGER_DSN` and adds a focused
  `quarantine.py` scenario seeding an owner-tagged `/hitl?tab=quarantine`
  review row; README/docs/port-matrix updated.
- **Outbox + ledger dispatcher recipe.** `LedgerOutboxDispatcher(ledger,
  execute)` wraps an outbox dispatcher with an `EffectLedger` or
  `PostgresEffectLedger`: it reserves a business-key intent and attempt before
  the external call, settles on success, records failed attempts while leaving
  the intent pending for retry/`reconcile_pending`, skips redelivered actions
  whose ledger intent already succeeded, and rejects terminal failed intents
  instead of re-sending. Core outbox remains usable without it; ledger calls
  run via `asyncio.to_thread` and `order_id_of=`/`kind_of=` map custom payloads.
- **Warehouse/table snapshot capture.** `TableSnapshot`, `WarehouseSource`,
  `TableRead`, `build_table_snapshot` and `verify_table_snapshot` keep
  `query_sha256`, `result_sha256`, `snapshot_id`/`as_of` temporal identity and
  environment metadata separate; verification reports `match`, `drift`,
  `unverifiable`, `same_extraction_newer_engine` and `environment_drift`, and
  `AuditReport.table_snapshots` renders pinned snapshots in the receipt.

## [0.46.0] — 2026-12-26

### Added

- **Typed `ToolLoop` lifecycle events.** `reactifact.tools` exports the
  `ToolLoopEvent` dataclasses `RoundStarted`, `RoundEnded`, `ToolCallsReady`,
  `TextDelta`, `ToolCallDeltaEvent`, `ReasoningDelta`, `ToolCallStarted`,
  `ToolResultReady`, `ObservationsFolded` and `FinalAnswer`; each has typed
  fields, `kind`, `to_payload()` and `to_dict()`. `Context.announce` progress
  payloads stay compatible, and deprecated `run_tool_loop(on_event=...)`
  callbacks are adapted back to their historical `(name, payload)` shape.
  Pass `on_event=` to `ToolLoop.run()` for a per-run listener, iterate
  `loop.iter_events(...)` for a live typed event stream, or use
  `ToolUse(..., on_typed_event=...)` / `create_tool_agent(..., on_typed_event=...)`.
- **Anthropic and Gemini native tool calling.** `AnthropicProvider` maps
  OpenAI-format history/tools to `tool_use`/`tool_result` blocks and streams
  `input_json_delta` fragments; `GeminiProvider` maps them to
  `functionCall`/`functionResponse` parts and streams function calls. Both
  preserve provider `raw` responses, usage/stop reasons and expose tool calls
  through `parse_tool_calls` / `ToolLoop` / `ToolUse(mode="native")` (including
  malformed-argument `ToolCall.parse_error`).
- **Provider parity: reasoning and structured output.** `LLMResponse.reasoning`
  and `LLMResponseChunk.reasoning` carry Anthropic `thinking` blocks, Gemini
  `thought` parts and OpenAI-compatible `reasoning_content`/`reasoning` outside
  the answer text. `MaskingLLM` restores placeholders in reasoning,
  `RecordingLLM` records it as `LLMCall.reasoning`, `ScriptedLLM` accepts it,
  and streaming `ToolLoop` emits it as `ReasoningDelta`. `response_format` maps
  natively for Anthropic (forced schema `tool_use` + JSON parse) and Gemini
  (`response_mime_type` + `responseSchema`); OpenAI-compatible providers keep
  forwarding it. Terminal stream chunks preserve usage and stop/finish reasons.
- **`ObservationStore` recipe.** `reactifact.recipes` exports
  `ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`
  and `make_observation_read_tool`: folded tool messages become
  `obs://<id> — <summary>` while the latest observations stay inline, and a
  paged `read_observation` tool retrieves stored full outputs (sync or async
  stores).
- **Trace-to-test scenarios.** `reactifact.testing` exports `TraceScenario` and
  `scenario_from_trace`; `ScenarioLab` adds `application` and `from_trace`.
  External artifact reads become inferred seeds (explicit `seed=` when clipped;
  truncated traces raise `ScenarioError`), `TraceScenario.save/load/verify`
  round-trips JSON and checks outcome/tool/agent drift, and
  `reactifact scenario --from-trace STORE [--run-id ID] [--output FILE]` exports
  a scenario from a SQLite `TraceStore` or `--dsn` Postgres store.
- **MCP lifecycle.** `reactifact.mcp` exports `MCPClient`,
  `mcp_stdio_client` and `mcp_http_client`: cached/refreshable tools
  (`tools`, `refresh_tools`, `refresh`), `attach(session)` after reconnect,
  `prefix=` namespacing (with `MCPTool.call_name` keeping the remote name), and
  `list_resources`/`list_resource_templates`/`read_resource`/
  `list_prompts`/`get_prompt`. Existing `mcp_stdio_tools`/`mcp_http_tools`/
  `mcp_tools` helpers accept `prefix=` too.
- **MCP server tracing and multiple trace dashboards.** `reactifact.mcp`
  exports `MCPTraceConfig`, `MCPTraceContext`, `MCPRequestInfo`, `McpToolCall`
  and `mcp_columns`; `create_mcp_server(..., tracing=...)` records one
  standalone `RunTrace` per `tools/call` with an `AgentSpan` (`agent="mcp"`),
  `ToolRun` and typed `McpToolCall` write artifact. Context is resolved per
  call (scope/session/metadata, optionally receiving `MCPRequestInfo` with
  tool, request id, transport, protocol version, clientInfo and MCP session
  id; the non-empty fields also appear on `RunTrace.metadata`), arguments are
  opt-in and outputs on by default, both redacted and bounded;
  `classify_error` can mark application-level error payloads without changing
  the MCP response, and tracing failures never fail the tool. The same bridge
  covers stdio and streamable HTTP and exports through the existing `Tracer`
  (limits/sampling/background queue/flush). Several `create_trace_router`
  instances can share one store with distinct prefixes, scopes and `columns`;
  `dashboard_id=` namespaces browser column/views preferences. The runnable
  `examples/chat_mcp` app shows a chat flow and MCP server in one FastAPI
  process with separate `chat`/`mcp` trace dashboards.
- **Declarative tool policies.** `reactifact.tools` exports `ToolPolicy`,
  `DefaultToolPolicy`, `ToolPolicyDecision`, `PolicyAction`,
  `evaluate_tool_policy` and `policy_guard`; `ToolLoop(tool_policy=...)` and
  `run_tool_loop(tool_policy=...)` evaluate allow/deny/approve before
  `guard_tool`. `DefaultToolPolicy` reads `destructive`/`requires_approval`/
  `mutating` metadata and the `Context` authorizer; blocked calls surface as
  `TOOL_BLOCKED` observations (`FORBIDDEN:`/`APPROVAL_REQUIRED:`) and each
  decision is recorded as a `tool_policy` trace decision.
- **Typed artifact expectations.** `reactifact.expectations` (also exported from
  `reactifact`) adds `Expectation`, enum `ExpectationOp` (`EQ`/`NE`/`IN`/
  `NOT_IN`/`EXISTS`/`NOT_EXISTS`/`GT`/`GE`/`LT`/`LE`/`CONTAINS`/`MATCHES`),
  `ExpectationAction` (`BLOCK`/`FLAG`), `ExpectationManifest`,
  `ExpectationResult`, `ExpectationViolation`,
  `build_expectation_manifest` and `evaluate_expectation`. Attach expectations
  to a node (`flow.node(..., expectations=[...],
  on_expectation_violation=ExpectationAction.BLOCK)`) and they are checked
  before commit: `BLOCK` raises typed `ExpectationViolation` with no patch
  committed; `FLAG` records an `ExpectationResult` artifact and trace decision.
  `ExpectationManifest` (content-addressed by expectation id/spec) is seeded in
  the Context before the first turn (including `Chat` sessions) and surfaced by
  `AuditReport.expectation_manifests`/`expectation_results` (JSON/Markdown).
- **Audit receipt version metadata, hash scope and canonicalization tags.**
  `reactifact.audit.AuditReport` now records `code_version`
  (`REACTIFACT_CODE_VERSION` or the installed reactifact version),
  `code_version_dirty: bool | None` (`REACTIFACT_CODE_VERSION_DIRTY` or
  explicit `build_report(..., code_version_dirty=...)`; `None` means unknown),
  `model_id`, `prompt_version` and caller-supplied `metadata` (for example a
  domain `policy_version`) alongside `context_sha256`; it also carries
  `hash_algorithm` (`sha256`), `hash_canonicalization`
  (`canonical-json-v1`, deliberately not named `jcs-v1` because it is
  sorted-key UTF-8 JSON, not full RFC 8785) and `hash_scope` (the exact
  canonical state fields covered) as machine-readable schema fields, and
  `report_to_markdown` renders them. `canonical_json`, `data_hash`,
  `artifact_hash`, `context_hash` and `build_report` accept a named
  `canonicalization=` tag; `register_canonicalizer(tag, fn)` lets an old receipt
  be re-derived with its old canonicalizer rather than keeping old branches in
  the main path. `context_hash` remains a canonical **state** fingerprint
  (artifact ids/types/versions/content hashes and relations), not a hash of
  code/model/prompt — both are documented explicitly.
- **Source capture receipts.** `reactifact.capture` adds `SourceCapture`,
  `ExtractorIdentity`, `CaptureStatus`/`ExtractionKind`, `ResolvedSource`,
  `build_capture` and `verify_capture_bytes`. `Source.resolve_captured()`
  returns content plus raw bytes/content type/revision
  (`FileSystemSource`, `CSVSource` and `WebSource` pin real bytes; custom
  sources fall back to a `partial` canonical-content capture and can override
  `capture_identity()`). `add_materialize_doc(..., capture=True)` writes a
  `SourceCapture` artifact linked `doc --extracted_from--> capture --
  materialized_from--> SourceRef` and records failed resolutions; `AuditReport.
  captures` + Markdown expose raw SHA-256, extractor identity and status, and
  `examples/fintech_audit` now includes captures in its audit report.
- **Approval lifecycle state in recipes.** `reactifact.recipes` exports
  `ApprovalState` (`approved`/`rejected`/`stale`/`expired`/`legacy`/
  `unverifiable`), shared by approval recipes and applications instead of
  being defined inside an example.
- **Hardened support example.** `examples/support` now uses order-scoped stable
  ids and `Decision.refund_key` (`refund:{order_id}`) for external idempotency
  (a policy bump keeps the same business key; `policy_version` stays in the
  Decision hash/approval binding), binds approval `PendingQuestion`s to the
  exact `Decision` content hash with the hash algorithm/canonicalization tags
  stored on the question (`decision_hash_algorithm`,
  `decision_hash_canonicalization`) and a TTL (`approval_ttl_seconds`), verifies
  untagged pre-0.46 pending questions with the frozen
  `reactifact.legacy.canonical_json_v1` canonicalizer (locked with a test
  vector) and marks them `LEGACY` (instead of mass `STALE`); missing
  binding/hash metadata or unsupported verifiers become `UNVERIFIABLE`, and
  stale/expired approvals keep distinct states in `Reply.approval_state` (so an
  expired request is not read as a manager rejection in the audit trail).
  `Reply.approval_hash_canonicalization` records the verifier tag used. The LLM reply
  validator now compares against the formatter's literal numeric/currency tokens
  with an exact multiset/length (rejecting `$1,000`, `€89.00`, repeated
  `$89.00`, bare duplicates and locale variants rather than subset-matching),
  and tests cover each negative path. The flow pre-registers two BLOCK
  expectations on `decide`; `receipt.py` builds an `AuditReport` for a final
  reply and the CLI prints a compact receipt summary while the web app exposes
  `/api/support/receipt/{session_id}`.
- **Capture stores, verification and attestation records.** `reactifact.capture`
  adds `CaptureStore`, `InMemoryCaptureStore`, `FileCaptureStore` (content-
  addressed raw bytes), `verify_extraction` / `ExtractionCheck`
  (`match`/`drift`/`unverifiable`), `Attestation` (including optional
  `output_sha256`), `verify_attestation`, `duplicate_attestation_keys`,
  `duplicate_attestation_outputs` and `capture_from_metadata`;
  `add_materialize_doc(capture=True, capture_store=...)` archives raw bytes and
  marks `raw_archived`. `CaptureReceipt` surfaces
  `attestation_key_collisions` and (for non-deterministic extractors, where
  byte-identical agreement is a signal rather than expected)
  `attestation_output_collisions`; these are flagged signals, not proof of
  attestor independence or truth.
- **Knowledge-pipeline capture.** `KnowledgePipeline(capture=True,
  capture_store=...)` attaches a `SourceCapture` to
  `Document.metadata["capture"]` (raw digest/size, source revision, extractor
  identity/config), propagates it into archive/chunk/index metadata, and
  records failed captures on `IngestFailure.capture`; `IndexSource` refs carry
  the capture metadata.
- **Extraction calibration fixtures.** `reactifact.testing` exports
  `FixtureCase`, `FixtureManifest`, `fixture_case`, `build_fixture_manifest`,
  `CalibrationStatus`, `CalibrationOutcome`, `CalibrationReport` and
  `calibrate_extractor`: frozen fixture hashes, separate fixture authorship,
  seeds, per-case outcomes and false-negative/false-positive rates. It is a
  measurement, not a per-run correctness certificate.

### Changed

- **Join ambiguity guards.** `flow.join` rejects a join group that lists the
  same artifact type twice (a type-keyed join cannot distinguish two same-type
  ports). `CorrelatedConsume`/`JoinConsume` default `on_duplicate="error"`:
  multiple same-type artifacts sharing a key raise `AmbiguousJoinError` before
  commit instead of silently picking the last in insertion order;
  `on_duplicate=LatestBy("version"|"created_at"|callable)` or a selector is an
  explicit opt-in. `AmbiguousJoinError` carries `JoinCandidate`s
  (`artifact_id`/`artifact_type`/`version`/`content_hash`), agent/node,
  triggering event, `run_id`/`generation`, `context_version`/`context_sha256`
  and `to_dict()` as a replay handle; `with_context()` enriches it and an
  isolated/aborted error can be retried from the same `Context`/session once a
  selector is configured. `verify_replay_state(error, context)` checks that
  same-Context retry is still on the recorded state: a `context_sha256` mismatch
  raises `ReplayStateMismatch` by default, whose `ReplayDrift` reports missing,
  changed (version/content hash) and newly matching candidates. `allow_drift=True`
  requires a non-empty `reason` (optionally `actor`) and marks the drift
  `mode="fresh_after_drift"`, `accepted=True`; call
  `record_replay_provenance(context, drift)` before the retry so the new run's
  `AuditReport.replays` (JSON/Markdown) distinguishes a true `replay` from an
  accepted-drift fresh run. `validate()` warns `join_multiple_producers` when a
  joined type has multiple declared producers; ambiguity never auto-creates a
  `PendingQuestion`. `AmbiguousJoinError`, `JoinCandidate`, `JoinCandidateDiff`,
  `LatestBy`, `verify_replay_state`, `record_replay_provenance`, `ReplayDrift`,
  `ReplayRecord` and `ReplayStateMismatch` are exported from
  `reactifact`/`reactifact.consume`.
- **SQLite `TraceStore` uses WAL for file databases** (`PRAGMA
  journal_mode=WAL`), alongside the existing one-transaction-per-batch export
  and retention pruning, so dashboard readers do not block the trace writer on a
  long-running box.

### Breaking

- **`ToolLoop.on_event` now receives a typed event object.** Subclasses
  overriding `on_event(name, payload)` must accept `event: ToolLoopEvent`;
  `event.to_payload()` returns the previous dictionary shape. The deprecated
  `run_tool_loop(on_event=...)` callback API is unchanged.
- **PostgreSQL tables now default to the `reactifact` schema.** `PostgresStore`
  (`runs`, `spans`, `tags`, `run_tags`, `hitl_questions`), `PostgreSQLKVBackend`
  (`kv_entries`, `append_entries`), `PostgresDocumentArchive`,
  `PostgresJobLedger` and `PgVectorIndex` create/use schema `reactifact`
  instead of the DSN's current/search_path schema (usually `public`). Pass
  `schema="public"` or `schema=None` to keep the legacy unqualified behavior,
  or another simple identifier for a custom namespace. If legacy tables exist
  in the connection's current schema and `reactifact` is empty, initialization
  raises an actionable error rather than hiding existing data; move tables with
  `ALTER TABLE public.<table> SET SCHEMA reactifact` or select `schema="public"`.
  Creating the schema requires `CREATE` on the database (or pre-create/grant the
  schema).

## [0.45.0] — 2026-12-22

### Added

- **Streaming native tool calls.** `LLMResponseChunk` now carries optional
  `tool_calls` (`ToolCallDelta`: `index`, `id`, `name`, `arguments` fragment)
  and `raw`; `OpenAICompatProvider.stream()` forwards `delta.tool_calls`
  instead of dropping them, and `MaskingLLM.stream()` preserves them.
  `reactifact.tools.native` adds `native_stream(...)`,
  `ToolCallAccumulator` and `NativeStreamAccumulator` to consume streamed
  text/tool-call deltas and assemble complete `ToolCall`s/`LLMResponse`.
  `RecordingLLM.stream()` records streamed tool calls in `LLMCall.tool_calls`,
  and traces now prefer the full OpenAI-wire `request.extra["messages"]` when
  building `LLMCall.messages`. `ToolCall.parse_error` records malformed
  argument JSON (while `args` still falls back to `{}` for compatibility).
- **`ToolLoop` class-first core loop (`reactifact.tools.loop`).** The
  canonical loop is now a reusable `ToolLoop(...)` subclassable class with
  `await loop.run(source, user=..., messages=..., resources=...)` (per-run
  transcript/observation state stays local to `run()`). It lives in core
  `reactifact/tools/loop/` (`models.py`, `execution.py`, `runner.py`,
  `loop.py`) and is exported from `reactifact.tools` alongside `ToolUse`.
  Hook methods that may be overridden on a `ToolLoop` subclass: `on_event`,
  `on_tool_result`, `guard_tool`, `compact_history`, `summarize_observation`,
  `fallback` and `redact_output`. Built-in tool-call parsing covers native
  `tool_calls` plus DSML/XML textual fallback, and malformed arguments surface
  `ToolCall.parse_error`.
- **Canonical loop capabilities.** `stream=True` emits `llm_delta` /
  `tool_call_delta` events through `on_event` (using `native_stream` +
  `NativeStreamAccumulator`); `on_event` also receives `tool_calls` per round
  alongside the lifecycle events. `guard_tool(tool, call)` blocks a call with
  a reason (`TOOL_BLOCKED`); malformed tool-call JSON fails early with
  `BAD_ARGS`; `compact_history(history, observations, round_no)` can rewrite
  or prune history after each round; `final_answer_on_budget=False` skips the
  forced provider call after budget exhaustion. Use `parallel=False` for
  strictly sequential calls.
- **`ToolLoop` budget and event ergonomics.** `ToolLoop(max_tool_calls=...)`
  overrides `resources.budget.max_tool_calls` (`0` executes no calls).
  `tool_call`/`tool_result` events carry `round`, `call_id` and `target_tool`
  (the real target for `invoke_tool`); `llm_delta` carries `round` and
  `tool_call_delta` carries `round`/`index`/`call_id`; `final` carries
  `stop_reason`/`budget_source`. `ToolLoopResult` adds `budget_source`
  (`tool_calls`/`seconds`/`tokens`/`cost`) and `last_assistant_text`;
  `final_answer_on_budget="last_text"` returns the last assistant preview
  without another provider call.
- **Domain `ToolLoop` example.** `examples/tool_loop_policy.py` is an offline
  runnable subclass showing `guard_tool`, `summarize_observation`,
  `on_tool_result`, streaming events and explicit `max_tool_calls`; MCP tools
  plug into the same `tools=` list.

### Changed

- `ToolLoop` is now the canonical class API: behavior hooks are overridable
  methods instead of constructor callbacks; per-run state lives in a
  `_LoopRunner` created by `run()`. Native `ToolUse` uses core `ToolLoop`
  directly (no `recipes` dependency). `reactifact.recipes.tool_loop` is now a
  compatibility shim for the deprecated wrapper; `ToolLoopResult` and
  `ToolObservation` remain re-exported from `reactifact.recipes`.

### Deprecated

- `run_tool_loop(...)` in `reactifact.recipes` is deprecated in favour of
  `reactifact.tools.ToolLoop(...).run()`. It still works as a compatibility
  wrapper, emits `DeprecationWarning`, and maps all previous callback/policy
  kwargs to the corresponding `ToolLoop` hook methods (including legacy
  `parse_calls=`, `on_tool_calls=`, `on_llm_delta=`,
  `on_tool_call_delta=`); it will be removed after the migration window.

### Fixed

- **Tool-call markup no longer leaks into final answers.** Both the normal
  no-tool-call finish and the forced final call after `max_rounds`/budget now
  check `looks_like_tool_markup`: a non-empty, markup-free `fallback(...)`
  answer is used (`stop_reason="fallback"`), otherwise `ToolLoopResult.text`
  is `""` instead of raw DSML/XML. `last_assistant_text` also skips markup.

## [0.44.1] — 2026-12-21

### Fixed

- **BudgetLLM token/cost overshoot now keeps the completed generation and its
  trace span.** When an agent's LLM call pushes `Budget.max_tokens` or
  `Budget.max_cost` over the cap, the runtime now commits the generation's
  patches, counts its runs, records its spans/LLM calls and then reports
  `budget_tokens_exceeded`/`budget_cost_exceeded` before stopping the next
  generation (works for both `arun()` and `arun_once()`). Previously the
  budget check in `_get_patches_to_apply()` dropped the completed result,
  left `RunStats.runs == 0`, and produced a trace with no spans or LLM calls,
  making it impossible to see which span consumed the budget. The trace's
  `outcome` decision now also carries usage and limit details.

## [0.44.0] — 2026-12-21

### Added

- **Tool metadata for catalogs and policies.** `Tool`/`@tool`/`FunctionTool`
  accept optional `title`, `group`, `tags`, `keywords`, `when_to_use`,
  `mutating`, `requires_approval` and `schema_version`;
  `DeferredToolGroup` accepts `title`, `tags`, `keywords` and `when_to_use`.
  Metadata feeds catalog search/filtering and domain approval layers without
  changing tool JSON schemas.
- **`ToolCatalog`: loaded vs active tools, search and selective loading.**
  `reactifact.tools.ToolCatalog` manages base tools plus
  `DeferredToolGroup`s with optional `ranker`, `resolver` and `formatter`
  hooks: `search(...)`, `load(group_id, tool_names=...)`, `resolve(name)`,
  `visible_tools(filter)`, `render_prompt()`/`render_groups()` and `fork()`.
  `load_tools(group_id, tool_names=[...])` now activates only the requested
  tools (loaded-but-unrequested tools stay cached); `tool_names=[]` activates
  none, omitting it preserves the old load-all behaviour, and unknown names
  return a structured `UNKNOWN_TOOL` error without changing state. Works in
  `run_tool_loop`, native `ToolUse` and JSON `ToolUse`.
- **`search_tools` and `invoke_tool` built-ins.** With
  `ToolCatalog(search=True, invoke=True)` loops expose `search_tools`
  (compact records, optional group/tags filters, `include_schema`, `limit`;
  app-specific `ranker`/`formatter` hooks) and `invoke_tool(name, arguments)`,
  which resolves active/loaded/lazy/`resolver` tools, validates arguments
  against the target schema and executes the target through the normal
  instrumented path (budget, retry, timeout, redaction, compaction,
  `max_observation_chars`). Observations and events show the real target tool
  name while keeping the original `tool_call_id`, and only the target's
  `ToolRun` is recorded.
- **Dependency-free JSON Schema validation for raw `Tool`s.**
  `Tool.validate_args(args)` validates raw tool arguments with a Draft
  2020-12 subset (`type`, `required`, `properties`, `patternProperties`,
  `additionalProperties`, `enum`, `const`, `anyOf`/`oneOf`/`allOf`/`not`,
  `if`/`then`/`else`, `items`/`prefixItems`, string/numeric/array bounds and
  local `$ref`). Invalid arguments fail with
  `ToolError(code="BAD_ARGS", retryable=False)` before execution; `FunctionTool`
  keeps Pydantic validation and returns the same `BAD_ARGS` shape instead of
  raising.
- **Examples.** The `tour` gains a `catalog` scene (metadata, lazy groups,
  selective `load_tools`, `search_tools`/`invoke_tool`, per-round
  `tool_selector` and target-named trace observations) and `devops` adds
  catalog metadata on its tools plus an offline `examples/devops/catalog.py`
  walkthrough.

- **Per-round tool selection (`tool_selector` / `ToolFilter`).**
  `run_tool_loop(..., catalog=..., tool_selector=...)` and
  `ToolUse(..., catalog=..., tool_selector=...)` (JSON and native) call the
  selector each round with a `ToolSelectionContext` (round, query, compact
  observations, active names, loaded groups) and apply the returned
  `ToolFilter` (groups, include/exclude tags, include/exclude names). Domain
  routing rules stay in the application; without a selector behaviour is
  unchanged.

## [0.43.0] — 2026-12-21

### Added

- **Model-facing tool observations without losing full results.**
  `ToolOutput` accepts `llm_text` / `llm_data` and tools can override
  `Tool.compact_for_model(data)` (or pass `@tool(compact_for_model=...)`).
  `run_tool_loop` and the JSON/native/HITL tool loops send only that compact
  representation in the model transcript while `ToolObservation.output`,
  `.data`, `.result` and `on_tool_result` keep the full result; redaction runs
  on the model-facing text. Added per-tool `max_observation_chars` (overrides
  the loop value) and `ToolObservation.model_output`.
- **Tool-loop context and scheduling controls.** `run_tool_loop` accepts
  `keep_recent_observations=N` and `summarize_observation=...`: older `tool`
  messages are replaced by a short summary while `observations` retains every
  full result, emitting an `observations_folded` event and trace decision.
  `deferred_tool_groups` now works in `run_tool_loop` and native `ToolUse`
  through a built-in `load_tools` tool. Tools declare `parallel_safe=False`
  (exclusive sequential barrier) and `concurrency_key` (same-key calls never
  overlap); `llm_visible=False` / `internal=True` hide internal tools from LLM
  schemas and execution.
- **Typed transcript slicing.** `Transcript.history(ctx, before_id=..., limit=...)`
  returns the ordered `TranscriptEntry` slice before an artifact, bounded to
  the last `limit`, for rewrite/summarize nodes.
- **Trace analytics, artifact history and run comparison.** `/api/traces`
  now returns per-run usage/error rollups (`llm_calls`, `tool_calls`,
  `error_count`, `max_span_ms`) and filters by `agent`, `has_errors`, duration
  and token bounds, with sorts for tokens/errors/LLM/tool calls/max span.
  Added artifact history (`GET /api/artifacts/{id}/runs`, included in the run
  page Artifacts card), trace comparison (`GET /api/traces/{id}/compare?with=…`
  plus the run page Compare card with `TraceDiff.to_dict()` metric/agent/
  artifact/LLM/field diffs), lighter session timelines
  (`include_artifacts=false`/`include_spans=false`), bulk delete/export
  (`POST /api/traces/delete`, `/api/traces/export?ids=…&format=jsonl`) and HITL
  filters (`agent`, `requested_by`, `answered_by`, `min_wait_ms`). The traces
  UI adds compact stat tiles, a responsive traces table (empty workspace/tags
  columns hidden, compact extra columns), error/LLM/tool columns, bulk
  export/delete, collapsed-by-default Artifacts with history in a wide modal,
  Compare and HITL agent/min-wait controls.

## [0.42.2] — 2026-12-20

### Fixed

- **Run-scoped HITL card and leaner trace reads.** The trace run page now shows
  only the HITL questions/answers asked, resumed, or answered by the selected
  run, using session timeline run entries (with explicit-id/event-artifact
  fallback) instead of every historical `PendingQuestion` read by a span. This
  removes unrelated session approval cards from a single run while keeping the
  full `/sessions/{id}` and `/hitl` history. Runtime span/commit reads now record
  only the artifacts actually resolved by a node's typed parameters (scalar
  parameters use the trigger/latest artifact; list parameters still read all
  candidates), so repeated HITL interactions no longer copy every old
  `PendingQuestion` or decision into later traces.

## [0.42.1] — 2026-12-20

### Added

- **Reliable, filterable trace columns.** `TraceColumn` now ignores `delete`
  tombstones and empty write payloads by default, supports `op_types`, multiple
  `agents` / `exclude_agents`, and `event_artifact=True` to select only the
  artifact that triggered a span. Added relation-aware
  `scope="related_run"` with `follow="resumed_question"` / `"answered_question"`
  so HITL answer runs can read values (such as the original `Question`) from
  their ask run and ask runs can surface the user's resolved reply, plus
  timeline-backed `chat_columns()` presets (`user_message`,
  `assistant_message`, `hitl_question`, `hitl_answer`). SQLite/Postgres columns
  extraction carries span trigger metadata and related-run resolution; devops
  and repair examples use the narrower `write`/related filters.

## [0.42.0] — 2026-12-19

### Added

- **Optional sandbox execution layer (`reactifact.sandbox`).** A
  backend-neutral, fail-closed boundary for untrusted or model-generated code:
  hierarchical `SandboxPolicy` / `DockerSandboxPolicy` / `E2BSandboxPolicy`
  models with per-backend type validation, `SandboxBackend` / `Sandbox`
  protocols, a `DockerSandboxBackend` / `DockerSandbox` reference backend
  driving the Docker/Podman CLI (default no network, read-only rootfs,
  non-root user, dropped capabilities, resource limits, command timeout and
  clipped output), a deterministic `FakeSandboxBackend` for tests and
  `ScenarioLab`, and `SandboxTool` / `sandbox_resource` for LLM tool loops and
  Flow node injection. Added the `reactifact[sandbox]` extra (no additional
  Python dependencies) and `examples/sandbox` showing typed
  `CodeTask → CodeResult` execution with a real Docker backend. Sandbox
  commands are traced as `OperationRun(kind="sandbox")` with command,
  backend/sandbox ids, policy type, exit code, timeout, and clipped/redacted
  output; the trace UI adds sandbox operation styling, metadata and a quick
  filter. Sandbox policy also bounds output bytes while reading (`max_output_bytes`);
  overflowing commands are killed with `output_limit_exceeded=True` and the
  container is closed. Docker/Podman hardening adds `--init`, `--memory-swap`,
  configurable `--ulimit nofile` and tmpfs sizes; cleanup failures are logged
  instead of swallowed, and an optional live isolation/cleanup test is gated by
  `TEST_SANDBOX_RUNTIME`. English and Russian sandbox docs were added and linked
  from the safety guide.
- **Typed operation kinds (`OperationKind`).** Added a `StrEnum` for built-in
  `OperationRun.kind` values (`embedding`, `index`, `retrieval`, `sandbox`),
  used by the embedding/index wrappers, knowledge queries and sandbox tracing.
  `OperationRun.kind` still accepts plain and custom strings so stored traces
  and external producers stay compatible; JSON wire values are unchanged.
- **Reusable index contract suite.** Added
  `reactifact.knowledge.assert_index_contract(index)` and ran it against
  `MemoryIndex`, `SqliteIndex`, `QdrantIndex`, `PgVectorIndex` and
  `ChromaIndex`: deterministic upserts, metadata/ACL/local `source_id` and
  keyword filters, per-source reconciliation, dimension/empty-vector errors,
  optional batch/keyword/count capabilities and `aclose()`. Custom adapter
  recipes in the knowledge docs show the same contract.
- **Linked HITL run trace timeline.** `RunTrace` now records
  `asked_question_ids`, `resumed_question_ids` (and compat
  `resumed_question_id`) so HITL questions link explicitly to the run that
  asked them and the run that resumed them; `TraceStore`/`PostgresStore` persist
  the id lists as JSON and migrate existing databases, and timeline enrichment
  is built only from trace-store rows/spans (no `SessionStore` access). The
  trace router adds `GET /api/sessions/{id}/runs`, `GET /api/sessions/{id}/timeline`
  and `/sessions/{id}`: a chronological chat-like transcript with user/assistant
  messages, paired HITL question/answer cards, artifacts and span summaries.
  Run pages show a **Human in the loop** chain (`Asked run → Answered run →
  answer artifact`) and bridge artifacts. Session timelines intentionally avoid
  numbering runs as Turns (1, 2, 3, …) because a `session_id` such as a user UID
  can be reused after the application resets its session; ordering is by run
  id/time and explicit HITL links. Legacy traces without the explicit id lists
  are linked heuristically via `PendingQuestion`/provenance refs, once per
  question. The common traces table groups HITL exchanges in an outlined
  group: with default newest-first order the answer run comes first (`HITL
  answer`, `resolves #ask`) and the ask run is indented below it as a `↳`
  ladder step (`HITL ask`, `answered`/`waiting`); chains form a descending
  staircase and waiting questions get an amber group outline. Row links,
  checkboxes, tags, sorting and filters keep working.
- **HITL ledger and inbox.** `TraceStore`/`PostgresStore` derive a
  `hitl_questions` table from stored traces (`asked_question_ids` /
  `resumed_question_ids`, `PendingQuestion` spans and `human:{id}` artifacts,
  with a one-time SQLite backfill): status `waiting`/`answered`/`expired`,
  asked/answered runs, wait time, typed resolution, answer artifact, schema,
  optional actor/channel metadata, and `notes.expires_at` deadlines.
  `GET /api/hitl` exposes filters/sort/pagination/stats; `/hitl` is a
  question-centric **HITL inbox** with stat tiles, filters, a row-per-question
  table and a slide-over detail drawer (asked → answered → resolution chain,
  typed answer, schema/notes, deep links). Added a static design preview at
  `.scratch/hitl-inbox.html`.
- **Session persistence and dashboard hot-path performance.**
  `PostgreSQLKVBackend` pools async connections per event loop
  (`max_connections=`, default 4), keeps `save_append` to one SQL round trip via
  `append_if_room` (snapshot check + append-log cap + insert), and loads
  snapshot+log in one query via `load_bundle` (SQLite implements both hooks too).
  `Tracer` background workers drain batches (`background_batch_size=`) using
  sink `export_many` (`PostgresStore`/`TraceStore` batch runs/spans in one
  transaction, falling back per trace on batch failure) and expose
  `background_stats` (`queued`/`enqueued`/`exported`/`failed`/`dropped`).
  Dashboard session timelines/exports use `get_many` bulk reads and Postgres
  column extraction batches span queries (`ANY(%s)`) instead of per-run
  queries.
- **Always-on tracing hot-path hardening.** `PostgresStore` pools async
  connections per event loop (`max_connections=`, default 4), batches span
  inserts with `executemany` (SQLite too), applies automatic retention pruning
  with a SQL-only unprotected fast path and amortized cadence (explicit
  `prune()` still runs immediately), and exposes `aclose()`. `Tracer` can
  export finished traces on background workers
  (`Tracer(background=True, background_workers=..., background_queue_size=...)`,
  `flush()`/`aclose()`), wired through `RunConfig.trace_background` for
  framework-built tracers; `Application.aclose()` and `Chat.aclose()` flush
  automatically. SQLite skips the HITL ledger backfill scan in the constructor
  (lazy on first `/api/hitl` query), and `Chat` skips a redundant final session
  save when the runtime already persisted the completed turn.

### Fixed

- **Correlated logging.** `get_logger(name)` now maps application module names
  to `reactifact.app.<name>` so they use the `configure_logging()` handler,
  formatter and correlation context while framework names stay under
  `reactifact.*`. Runtime logs now carry `generation` per generation
  and `agent` while an agent executes; `request_id` from
  `runtime.arun(request={"request_id": …})` and HTTP `X-Request-ID` propagates
  into logs and hooks. Framework modules that still used stdlib loggers
  (tracing, chat, knowledge, structured/tools/masking/eval/daemon) now use
  `get_logger`, old configured handlers are closed on reconfiguration, and
  `tests/test_logging.py` is restored for the typed Flow API. Docs corrected
  to match the actual correlation scope and note that logs are not redacted.
- **PgVector reopening and concurrency.** `PgVectorIndex` now reads the vector
  dimension of an existing `vector(n)` table when `dimensions=` is omitted
  (instead of returning empty results / skipping reconciliation), rejects a
  mismatched upsert before writing, and serializes all DB operations on its
  connection. Tests cover existing-table inference/mismatch and SQL/control
  flow through a fake psycopg driver.
- **Index parity edge cases.** `MemoryIndex.keyword_search` and
  `SqliteIndex.keyword_search` now omit zero-score non-matches (matching the
  remote indexes and avoiding noise in hybrid RRF); both gained an idempotent
  `aclose()`. `QdrantIndex.count()` returns `0` before its collection exists,
  matching the other indexes instead of failing with a 404.

## [0.41.0] — 2026-12-19

The next release line replaces the 0.40 `Group` / `Step` / `Pipeline`
authoring layer with typed **`Flow`** graphs and stages. It also carries the
conformance, durability, provider and trace/contracts hardening prepared after

### Breaking

- **Typed `Flow` is now the single authoring model.** `Flow`, `FlowStage`,
  `NodeHandle`, `Port`, `InputPort`, `AnyOfPort`, `TypeRegistry`, `Unscoped`
  and the typed result primitives (`Linked`, `Updated`, `Deleted`,
  `Deletion`, `Human`, `Outbox`, `DeletionEvent`) replace the old
  `Pipeline` / `Group` / `Step` / `@step` / `Select` / `Read` surface.
  `reactifact.group`, `reactifact.pipeline`, `reactifact.step` and
  `reactifact.quick` are removed, as are the legacy `Ensure` / `Emit` / `Edit` /
  `Drop` / `Relate` instructions and top-level `Pipeline` / `Stage` /
  schedule re-exports. `Application` is now built from `flow.compile(...)`
  (`flow.run(...)` for a fresh context); `Stage` and schedule types live under
  `reactifact.runtime.schedule`, and `validate_contracts(groups=...)` validates
  compiled Flow groups.
- **Recipes are typed Flow builders.** `reactifact.recipes` builders accept
  `Flow | FlowStage` and return typed ports/handles instead of legacy
  `Step`/`Pipeline` objects. `recipes.llm_step(...)` is a typed Flow node
  (`source` port → `output` model port). Memory, cleanup, search/resolve,
  identity, approval, plan/execute, reflection, routing, status, tool loops,
  map/reduce and swarm recipes were migrated; the old `Pipeline.on(...)`
  examples and `reactifact.recipes._effects` helper are gone.
- **Examples, templates, skills and docs use typed Flow.** The bundled
  examples (`support`, `fintech_audit`, `forklab`, `devops`, `medic_lab`,
  `repair`, `knowledge`, `crew`, `starter_app`, tour/swarm scenes), generated
  app/daemon/chat templates and agent skills were migrated. The 0.41 migration
  guide is not written yet.

### Added

- **Typed Flow graph and native compiled scheduler.** `flow.node(...)` mounts
  sync/async typed callables; `flow.input` / `flow.watch` declare external
  ports; ports support `.created`, `.updated`, `.changed`, `.deleted`,
  `.where(...)`, `.debounce()`, `.readonly()`, `.subclasses()` and
  `node.case(Model)`; `flow.any_of(...)` and `flow.join(..., key=...)` express
  alternatives and correlated all-of wakes. `flow.validate()`,
  `flow.describe()`, `flow.wiring()`, `flow.artifacts()` and `flow.mermaid()`
  expose static contracts/wiring. `Flow` compiles once to a cached
  `CompiledFlow` snapshot (`CompiledGroup` / `CompiledNode`) and invalidates on
  Flow mutation.
- **Staged execution.** `with flow.stage(name, wake=..., reopen=...) as s:`
  returns a `FlowStage` builder (`s.node(...)`); stages compile to ordered
  `Stage` / `StagedSchedule` quiescence barriers with `turn` / `context` /
  `events` wake modes and optional `reopen=True`. Recipes accept `Flow` or
  `FlowStage`; a staged Flow cannot mix flat and staged nodes.
- **Typed results, provenance and lifecycle validation.** Node return
  annotations support models, `Artifact`, `Linked`, `Updated` (optimistic
  update), `Deleted` (+ built-in `Deletion` marker and `DeletionEvent`),
  `Human`/`PendingQuestion`, `Outbox`, lists/tuples and `None`. Optional
  `Injected[T]` dependencies, typed `ResourceKey`s and the public `Unscoped`
  marker work through Flow nodes. Validation tracks artifact lifecycle states
  (so `created → Updated[T]` is not a cycle), treats `Deletion` as a terminal,
  and checks staged edges/order.
- **Typed Flow contracts page.** `flow.describe()` now exposes stages, typed
  input/output ports, stage metadata (`name`, `order`, `reopen`, `wake`,
  `nodes`) and JSON/Markdown/Wiring parity (`stage` column and stage
  sections). The contracts page shows seed/answer, stage sequence, validation
  summary, one node card per native Flow node with lifecycle-port chips,
  stage-grouped tree, and one switchable `Flow` / `Artifacts` Mermaid graph
  with clickable filtering. The contracts report was split into `models`,
  `describe`, `serialize`, `ports`, `mermaid`, `html` and `markdown` modules
  behind the existing `reactifact.contracts.report` facade.
- **Trace evidence and decisions UX.** Traces persist `AgentSpan.stage` across
  SQLite/Postgres and record `StepRun`, per-node produce runs, `LLMCall.step`
  and `ToolRun.produce` so steps/outputs stay visible. The trace UI groups by
  stage, shows output artifact chips, timeline/causal details and richer
  decisions: `stage_enter`/`stage_settled` record order, wake, reopen, nodes,
  runs and duration, and all decisions show time/detail chips. Evidence graphs
  hide internal `Deletion` audit markers by default while keeping deleted
  domain artifacts dashed.
- **Typed single-call recipe and CrewAI onboarding.** Added
  `recipes.llm_step(...)`, the `reactifact-from-crewai` skill and a runnable
  `examples/crew` support crew port. New Flow examples
  (`examples/flow_quickstart.py`, `examples/node_flow.py`) show the typed
  authoring path; `reactifact contracts MODULE` also discovers a module-level
  Flow definition.
- **Durability and compatibility fixtures.** Added a versioned 0.40 storage
  fixture corpus and cross-process crash/restart coverage for
  `SQLiteKVBackend` / `FileKVBackend` sessions (pending triggers, crashes after
  saved generations, `per_turn` mid-turn rollback, persisted outbox retries,
  deadline/shutdown/cancel state), plus a live PostgreSQL CI tier for the
  shipped stores (`PostgreSQLKVBackend`, archive, ledger, pgvector, trace tags).
  The A2A interop test against the official `a2a-sdk` client was restored for
  the current Flow API.

### Changed

- **Provider retry and streaming semantics.** Transient retries now cover
  `408`, `429`, all `5xx` and transport errors with jittered exponential
  backoff, numeric/HTTP-date `Retry-After` (capped at 60 s), and retry streaming
  calls only until the first yielded chunk. Chat, embedding and media providers
  share the policy; the knowledge HTTP client uses the same retryable status
  set. OpenAI-compatible, Anthropic and Gemini streams propagate
  `finish_reason` and usage on terminal chunks. `LLMRequest.headers` forwards
  per-call HTTP headers by all built-in chat providers and participates in the
  `CachingLLM` key; `LLMRequest.extra` forwards provider-specific payload fields.
  Docs clarify the native tool-calling wire support scope.
- **Durability semantics.** Append-backend snapshot compaction is atomic with
  clearing append entries; outbox failure state is persisted before a
  dispatcher exception re-raises; deadlines, cancellation and shutdown preserve
  the last committed generation and trigger batch according to the save policy.
  English/Russian durability docs and storage fixture notes were updated.
- **Trace/UI and contracts wording.** The trace dashboard shows stages, writes,
  detailed decisions and a cleaner evidence graph; the contracts page uses
  `nodes` terminology in UI while retaining the JSON `agents` key for
  compatibility. `demo-web.gif` was regenerated for the new contracts page.
  Docs, README, constitution/roadmap, architecture decision records, generated
  reference and skills were rewritten around typed Flow and current positioning.
- **CI maintenance.** The PostgreSQL job now runs the current native trace-store
  tests, and the A2A interop job runs the restored `a2a-sdk` interop test.

### Fixed

- **`GuardrailViolation` under `isolate_errors=True`** now drops only the
  blocked agent's generation and calls `on_agent_error`, while unrelated agents
  keep committing.
- **Persisted outbox failure state** is now saved before the dispatcher error
  propagates (and `flush_pending_actions()` follows the same path).
- **Append-log compaction crash window** no longer replays stale entries over a
  new snapshot after a crash between snapshot write and append clear.
- **Anthropic usage accounting** normalizes non-streaming `input_tokens` /
  `output_tokens` into `prompt_tokens` / `completion_tokens`; streaming
  `finish_reason` is preserved, including terminal chunks with no text.
- **Flow correctness fixes:** optional injected/keyed resources resolve as
  optional, `Unscoped` is public and propagates through compilation, Flow
  snapshots are cached/invalidate on mutation, `ScenarioLab`/`Scenario`
  forward `request=`, and memory recipes separate wake ports from collected
  `message_types`. Stage-aware validation catches dead/staged edges and
  `Deletion` is accepted as a terminal.
- **Trace visibility fixes:** native step/output recording is restored after
  the compiled migration, stages persist across trace stores, and the evidence
  graph no longer drowns in internal `Deletion` markers.

## [0.40.0] — 2026-12-17

### Breaking

- **API consolidation: one canonical name per concept.** Removed the remaining
  compatibility aliases before 1.0: `Agent`, `ToolUseAgent`,
  `HITLToolAgent`, `normalize_agents`, `pipeline_agents` (including the
  fragment fallback), `FromKey`, `Pipeline.add`, `Daemon.runner`,
  `Step.read_specs`, the `reactifact.agent` package, and the
  `Artifact.at/history/diff/get_all_versions` bridges. Use `Group`,
  `ToolUseGroup`, `HITLToolGroup`, `normalize_groups`, `pipeline_groups`,
  `Annotated[T, KEY]`, `pipeline.mount(...)`, `daemon.app`,
  `step.wake_specs()`, and `Context.artifact_version`/`version_history`/
  `find_versions`; see the [0.40 migration guide](docs/en/migration-0.40.md).
- **`agents=` / `schedule=` aliases removed.** `Runtime` and
  `validate_contracts` take `groups=` only; `Runtime` takes `turn_schedule=`
  only; `Runtime.agents` / `Pipeline.agents` / `Application.agents` /
  `PipelineDefinition.agents` are gone in favour of `.groups`, and
  `Runtime.schedule` / `Application.schedule` / `Pipeline.schedule()` are gone
  in favour of `.turn_schedule`.
- **`Stage` speaks `groups`.** Its dataclass field and constructor keyword are
  `groups` (and `stage.groups`), not `agents`.
- **`Group.agents()` and `.agents()` source fallback removed.** Use
  `Group.as_units()` / `.as_units()`.

### Changed

- **The public API freeze test now pins 43 documented modules**, including the
  optional `knowledge`, `quick`, `masking`, `audit`, `redaction`, `viz`, `web`,
  `testing`, `mcp`, `a2a`, `replay`, `verify`, `metrics`, `guardrails`,
  `authz`, and `quota` surfaces (`tests/test_public_api.py`).
- **Docs and skills use the canonical vocabulary.** Removed alias instructions
  from API docs, quickstart, durability/concepts pages, examples and current
  skills; added `docs/en/migration-0.40.md` and `docs/ru/migration-0.40.md`
  and refreshed the roadmap for the path to 1.0. Removed the stale 0.30–0.33
  migration checklists from the bundled `reactifact` skill; the skill now ships
  one current `references/migration.md` (with the full guides remaining in
  `docs/en/migration-*.md`).

## [0.39.0] — 2026-12-15

### Added

- **Canonical hashing module (`reactifact.hashing`).** One canonical JSON
  profile (`canonical_json`: sorted keys, compact separators, UTF-8, no
  NaN/Infinity) plus `content_hash`, `sha256_hex`, domain-separated
  `domain_hash` / `verify_domain_hash` (`sha256:<hex>`) and `HASH_PREFIX`.
  Artifact payload hashing and commit ids now delegate to the shared helper.
- **`Context.apply_patch(patch, author=, message=)`.** Applies a `Patch`
  atomically as one commit outside a runtime turn (optimistic `expected_version`
  validation, writes, commit log/events); empty patches are rejected. The
  runtime's `PatchApplicator.apply` delegates to the same `reactifact.patcher`
  implementation.
- **`Context.erase(artifact_id, reason=)` and `Tombstone`.** Unlike `delete`,
  erasure removes the artifact's payload from state, every retained version,
  relations and history (commits touching it are scrubbed to content-free
  deletes and serialized blobs no longer carry it), leaving a content-free
  `Tombstone` artifact (`tombstone:<artifact_id>`) as an audit marker.
- **`MemoryStore` metadata and namespace hand-off.** `MemoryRecord.metadata`
  carries JSON metadata through `put` / `remember` / `remember_artifact`;
  `record_hash(record)` is a stable content fingerprint (namespace/timestamps
  excluded); `export_namespace` / `import_namespace(records, dry_run=…)` move
  or mirror a namespace.

### Changed

- **Memory recipes accept `provenance=` and link to the trigger.**
  `WindowSummarizer`, `WindowPruner` and `RollingDigestSummarizer` forward
  `provenance=` to `Step` instead of requiring a post-construction attribute
  patch; the summarizers also resolve `trigger`, so `provenance=DERIVED_FROM`
  now creates real `derived_from` edges from the created summary/digest to the
  artifact that woke the fold.
- **`RouterLLM.stream()` failover.** The provider failover wrapper now moves to
  the next provider when a stream fails before yielding its first chunk; once a
  chunk was delivered the error propagates (no mid-stream replay).
- **Trace dashboard layout.** The sidebar is narrower (`220px`, collapsed
  `54px`), `main` uses tighter horizontal padding without a `1760px` ceiling,
  and table cells/columns are tighter so fewer columns trigger horizontal
  scrolling.
- Canonical JSON hashing rejects `NaN` / `Infinity` values with `ValueError`
  instead of serializing non-standard JSON tokens. Hashes for valid JSON
  payloads are unchanged.

## [0.38.1] — 2026-12-14

### Added

- **`Document.metadata` end to end.** `Document` now carries the connector's
  metadata (`sourceUrl`, path, project, page id, update time, …); built-in
  extractors copy it from `RawDocument.metadata`, and `SqliteDocumentArchive` /
  `PostgresDocumentArchive` persist it (with an automatic column migration for
  existing 0.38 archives). `IndexSource.resolve_document(ref)` returns the
  whole `Document`, and `asearch` merges archived metadata into
  `SourceRef.metadata` for `expand="section"|"document"`.
- **`document_text` / `archive.get_text`.** A flat text body for a `Document`
  (exported from `reactifact.knowledge`) and a text read on the built-in
  archives, so a citation store no longer needs a custom adapter.
- **Confluence allowlist and automatic children.** `allowed_spaces=` filters
  both enumerated spaces and explicit `page_ids` (defaults to `spaces`, so the
  old behaviour is unchanged); `include_children="auto"` fetches child pages
  only when the storage HTML contains a `children`/`pagetree` macro.
- **GitLab last-commit metadata.** `GitLabConnector(include_last_commit=True)`
  records the last commit date in `DocumentMeta.updated_at` and in
  `RawDocument.metadata["updated_at"]`/`["last_commit_date"]`; it traverses the
  tree non-recursively (GitLab's `with_last_commit` cannot combine with
  `recursive`) and falls back to the commits API on older servers.

## [0.38.0] — 2026-12-13

### Added

- **`ProgressKind` and a `tool` progress kind.** `reactifact.streaming`
  exports a `ProgressKind` string enum (`RUN_START`, `STATUS`, `AGENT`,
  `TOOL`, `RUN_END`); custom app kinds remain plain strings. `ToolUse`,
  `ToolUseHITL` and `run_tool_loop` now announce `kind="tool"` with
  `phase="start"`/`"end"`, `tool`, `ok` and `latency_ms`, instead of a broad
  `agent` status.
- **A distinct `tool` chat frame.** `ChatEventKind` is a string enum
  (`session`/`status`/`tool`/`message`), `ChatEvent` carries the original
  `ProgressEvent.data` and `source_kind`, and `Chat` forwards `status` and
  `tool` by default (deduplicated by kind, message and data). The canonical
  router emits `tool` frames with `{"message", "data", "source_kind"}`.
- **SSE helpers.** `reactifact.web` now exports `SSEEvent`,
  `sse(..., id=, retry=)`, `sse_stream(events, heartbeat=…)` and
  `create_sse_response(events, …)`: keep-alive `: ping` comments without
  cancelling a slow producer, one `error` frame on a producer crash, a
  terminal `done`, and no error frame for a client disconnect.
  `create_chat_router` gains `error_event=` and `heartbeat=`.
- **`Select.by_id` and `Select.by_key`.** A typed input can read one exact
  artifact instead of the latest match: `Annotated[Answer,
  Select.by_id("answer:42")]` or
  `Annotated[Answer, Select.by_key(AnswerKey, qid)]`. The contract describes
  the condition as `id == ...`; define the key at module level when the step
  module uses `from __future__ import annotations`.
- **Per-parameter `selects=` mapping.** `@step(selects={"doc": Select[Doc]...})`
  and `Step(selects={...})` narrow individual inputs by parameter name without
  `Annotated`; construction validates unknown names, collaborators, multi-type
  unions and bound-type mismatches, and rejects a conflicting inline `Select`.
- **GitLab, Confluence and in-memory connectors.** `GitLabConnector` reads a
  project or a whole group directly (globs, project include/exclude,
  blob-SHA fingerprints, raw file fetch, no local mirror);
  `ConfluenceConnector` indexes spaces and/or page ids with version
  fingerprints, a space allowlist and card/full content modes;
  `InMemoryConnector` covers tests, product profiles and static documents.
- **Full-text archive.** `SqliteDocumentArchive` / `PostgresDocumentArchive`
  keep extracted documents for `IndexSource(expand="document",
  archive=...)`; `KnowledgePipeline(archive=...)` writes and reconciles them.
- **Query-only `IndexSource.from_index`.** Search an existing index and resolve
  sections/documents from an archive without a connector or `_NullConnector`.
- **`ingest_all(close=True)`.** Closes each pipeline in the same event loop
  after its run, including failures, when the batch owns the pipelines.
- **`KnowledgeRefresher`.** A single-flight startup/interval helper for small
  in-process apps; it does not replace the ledger/cron for a fleet.
- **`reactifact-knowledge` skill.** The ingestion surface (connectors,
  extractors, indexes, archive, jobs) is now a focused skill; `reactifact-rag`
  keeps query-time sources, citations and RAG recipes.
- **More knowledge formats and stores.** `XlsxExtractor` (one section per
  sheet), `PptxExtractor` (one per slide), `XmlExtractor` (path-addressed
  leaves, `defusedxml`), plus `GcsConnector` and `AzureBlobConnector` with
  generation/ETag fingerprints. New extras `knowledge-gcs`,
  `knowledge-azure`, `knowledge-xml`; `knowledge-office` now ships
  `openpyxl` and `python-pptx`.
- **Offload policy.** `OffloadMode` (`inline`/`thread`/`process`) and
  `OffloadPolicy`; built-in extractors are `OffloadedExtractor`s that run
  `extract_sync` off the caller's loop, and docstore commits follow
  `OffloadPolicy.io`. `KnowledgePipeline(offload=...)` applies it to the
  default `AutoExtractor`.
- **`reactifact knowledge sync|jobs`.** One-shot runner for cron, Kubernetes
  CronJob and Celery/Dramatiq; `--cron` for a single-process scheduler
  (`knowledge-scheduler` extra), environment configuration, `--json` and
  stable exit codes.
- **Job ledger and worker contract.** `IngestSpec`, `PipelineRegistry`,
  `run_specs`/`run_specs_sync`, `FailureKind`/`failure_kind`, `IngestStatus`
  and `IngestReport.skipped`. `SqliteJobLedger` (default),
  `PostgresJobLedger` (`pg`) and `NullLedger`; a partial unique index over
  active rows prevents two runs of one source.
- **`/knowledge` jobs UI.** `GET /api/knowledge/jobs` (filter by source/status),
  job detail and cancel (cooperative: the runner polls the ledger and stops
  between documents); the page shows status, duration, docs/chunks, attempts
  and errors. Mount with
  `create_http_app(knowledge=(docstore, index, ledger))`.
- **OOXML guards.** Zip-bomb and size checks before DOCX/XLSX/PPTX parsing;
  `XlsxExtractor(max_cells=...)` and `XmlExtractor(max_nodes=...)` reject
  pathological inputs.

### Changed

- **`reactifact.chat` is a package now.** The 1.6k-line module is split into
  `events`, `reply`, `turn`, `memory`, `engine` and `facade`; the public
  surface (`Chat`, `ChatEvent`, `ChatEventKind`, `ChatReply`, `ChatMemory`,
  `ChatConfigError`, `run_message`, `default_session_state`, `SummarizeFn`) is
  unchanged, so `from reactifact.chat import …` keeps working.
- **The FastAPI chat template and the medic-lab / fork-lab examples** build
  their SSE responses with `SSEEvent` / `create_sse_response` instead of a
  hand-rolled `_sse` + `StreamingResponse`; the devops/repair clients and
  console loops render the new `tool` frames.

### Breaking

See the [0.38 migration guide](docs/en/migration-0.38.md) for the client-side
checklist and opt-outs.

- **`tool` frames are on by default.** `Chat` forwards `("status", "tool")`
  progress kinds, so the canonical SSE stream gained an `event: tool` frame.
  A client that maps unknown kinds to its terminal reply must handle `tool` or
  ignore it; `status_kinds=("status",)` / `forward_kinds=(...)` restore the old
  three-frame contract.
- **Tool announcements moved from `agent` to `tool`.** `ToolUse`, `ToolUseHITL`
  and `run_tool_loop` publish `kind="tool"` with `phase`, `tool`, `ok` and
  `latency_ms`; an app that opted into `agent` to show «Calling tool…» must add
  `"tool"` to `status_kinds`.
- **`create_chat_router` enables keep-alive and error frames.** The stream sends
  `: ping` comments after 15s idle and one `error` frame on a mid-stream crash;
  disable with `heartbeat=None` / `error_event=None`. Progress payloads may
  also carry `data` and `source_kind`.
- **`ChatEventKind` is a `StrEnum`.** Comparisons still work, but
  `ChatEvent.model_dump()["kind"]` is an enum member (use `mode="json"` or
  `str(kind)`), and the OpenAPI schema references `$defs/ChatEventKind` instead
  of an inline enum — regenerate generated clients.
- **`reactifact.chat` is a package.** Imports are unchanged; `__module__` now
  points at `reactifact.chat.events`/`facade`/…, and pickles written by 0.38
  require 0.38+ (0.37 pickles still load).

## [0.37.0] — 2026-12-11

### Added

- **`ProviderEmbedder(dimensions=...)`.** The knowledge adapter now enforces
  the configured vector size and the number of returned vectors, and carries
  the size in its `signature`; an app no longer needs a
  `DimensionCheckedEmbedder` subclass to guard a model swap before Qdrant or
  SQLite is written.
- **Embedder cache identity includes the endpoint.** `OpenAICompatEmbedder`
  exposes a `signature` with a hashed base URL, and `ProviderEmbedder` prefers
  a provider signature over `type:model`. Switching `AI_EMBEDDING_ENDPOINT`
  no longer reuses vectors from another endpoint under the same model name.
- **Index-level dimension guards.** `QdrantIndex(..., dimensions=N)` and
  `SqliteIndex(..., dimensions=N)` reject a wrong vector before any write and
  name the expected size; an existing collection/index with a different size
  fails with `collection ... is X-dimensional, but expected N`.
- **`LLMCall` records the tool surface.** `available_tools`, raw `tool_calls`,
  `parse_mode` (`native`/`textual`), `temperature`, `max_tokens` and
  `response_format` make "the model saw no tool" distinguishable from "the
  model saw the tool and did not call it".
- **Knowledge operations in traces.** `OperationRun` records embedding,
  index (`search`/`upsert`/`keyword_search`/`count`) and
  `knowledge.query`/`query_by_vector` calls on the agent span, with
  latency/status/counts/dimensions/cache hits. Retrieval rows carry the
  (redacted, clipped) query text and `source_id`, so a trace shows what was
  asked, not only how many hits came back.
  `KnowledgePipeline` and `query()` install `instrument_embedder`/
  `instrument_indexer` automatically; outside a traced runtime they are
  pass-through, so sync/ingestion stays in logs. `TraceLimits` adds
  `max_operations_per_span`. The Work view shows a **Knowledge operations**
  block (tools and LLM calls stay in their own sections) with a kind badge,
  `rag`/`embedding`/`index` quick filters, a per-span operation
  count and coloured timeline bars. The trace palette is now one colour per
  concept: teal artifacts/events, green steps, indigo LLM, amber tools,
  violet embedding, sky index, pink retrieval.
- **Nested knowledge operations.** `OperationRun` carries `id`, `parent_id`
  and `depth`; the tracer keeps a task-local operation stack, so embedding and
  index calls nest under their `knowledge.query` (UI tree, Langfuse/OTLP parent
  spans). Old traces read as flat operations.
- **Ingest batch status and orchestration.** `IngestReport.status`
  (`ok`/`partial`/`failed`) and `error`; `IngestJob` and
  `ingest_all`/`ingest_all_sync` run several pipelines and return a failed
  report instead of raising, keeping input order.
- **Fuller operation attributes.** Retrieval records `filters`,
  `principals_count`, `min_score`, `max_per_document`, `rerank`/`mmr` (as
  booleans); index `search`/`keyword_search` records filters and principal
  counts. Nested dict/list attributes are redacted and clipped recursively.
- **Embedder identity in traces.** Embedding operations carry
  `provider_signature` and `model`, so an endpoint/model change is visible
  next to the cache hit/miss counts.
- **Live scenario events.** `ScenarioLab(..., on_event=...)` streams
  `ScenarioEvent`s (`agent_start`, `agent_end` with the isolated error,
  `tool_end`, retries, turn boundaries) while the run is still going; the CLI
  prints each scenario's failure immediately and `--live` streams agent starts/
  errors (default on for a TTY).
- **Operation assertions and report counts.** `reactifact.testing` adds
  `result.operations` (`called`, `count`, `with_attr`, `never_called`) and
  `ScenarioReport.operations`/`embedding_calls`/`index_calls`/`retrieval_calls`.
- **Langfuse/OTLP parity for the new trace data.** Both exporters emit a child
  span per `OperationRun` and carry the operation attributes; LLM generation
  spans include `available_tools`, `tool_calls`, `parse_mode`, `temperature`,
  `max_tokens` and `response_format`.
- **`ChromaIndex(dimensions=...)`.** Chroma now accepts the same explicit
  preflight size as Qdrant/SQLite/PgVector, instead of only pinning the size on
  the first upsert.
- **`CompositeTracer` is a `Tracer`.** `Runtime(tracer=...)` accepts a
  `CompositeTracer` or any iterable of tracers without wrapping it again, so
  its `TraceLimits` are preserved.
- **Testing helpers.** `reactifact.testing.ScriptedLLM`/`QueueLLM` queue
  `LLMResponse`, strings or raw OpenAI bodies (`raw=True`), including native
  `tool_calls`, for multi-round deterministic tests.
- **`IngestReport` carries `source_id` and `duration_ms`**, so a sync
  orchestrator no longer has to wrap every pipeline just to record which source
  ran and how long it took.

## [0.36.3] — 2026-12-11

### Fixed

- **LLM calls from child tasks keep their agent attribution.** `RunTracer`
  now uses a ContextVar set around `agent.run()` (and `run_fallback`), which
  `asyncio.gather`/`create_task`/`TaskGroup` and `asyncio.to_thread` inherit.
  Previously a call made in a child task landed under the empty agent key, so
  it disappeared from `AgentSpan.llm_calls`, `RunTrace.llm_calls`, token
  totals and `on_llm_delta`; fallback steps had the same gap.

## [0.36.2] — 2026-12-10

### Added

- **`Injected[T]`.** A generic alias for `Annotated[T, Inject()]`, so a
  registered pydantic service can be injected as `settings:
  Injected[Settings]`; it keeps the static type, stays out of the tool JSON
  schema and resolves from `RuntimeResources` exactly like the explicit
  `Annotated` form. `NewType` brands (`Injected[Providers]`) make type-level
  keys usable the same way.
- **`run_tool_loop` outside a step.** It accepts `Context`,
  `RuntimeResources`, `LLMProvider` or `None` (like `native_complete`), plus
  `resources=` for the provider/`None` cases; no `Context` is required just to
  carry the provider. `on_tool_result(observation)` exposes the full
  `ToolObservation` per call, and `ToolObservation.result`/`data` keep the
  original `ToolOutput` instead of flattening it to text.

### Fixed

- **`Injected[...]` is a resource in the step contract.** Static validation
  now skips `Inject()`-marked parameters (`_derive_consumes`), so an
  `Injected[Settings]` step no longer reports `unknown_input`; a bare pydantic
  model is still an artifact until seeded (`resource_types=[Settings]`), which
  `validate_contracts` now honours directly.
- **`NewType` resource keys resolve in steps.** `_resolve_service` looks up
  non-class type keys before skipping them, so
  `resources.register(Providers, ...)` works with `providers: Providers` (and
  `Injected[Providers]`); a missing required brand raises
  `MissingResourceError`, an optional one is `None`.
- **`Injected[T] | None` and `Injected[T | None]` are equivalent.** The marker
  is found through an outer optional union, and tools/steps unwrap either
  spelling; an optional injected service missing from resources stays `None`
  instead of falling through to the trigger artifact.
- **`run_tool_loop` resolves injected tool services outside a step.** It now
  forwards `context.resources` to `execute_tool`, so a plain-class dependency
  works from scripts, daemons and tests, not only inside a step.
- **A tool exception becomes an observation.** `_execute_one` catches
  `Exception` and reports `Type: message` back to the model; the loop continues
  instead of aborting the turn. Raw exceptions are not retried; use
  `ToolError(retryable=True)` for that.
- **Tool-call ids are non-empty and unique.** `parse_tool_calls` synthesizes
  `call_N` for missing or duplicate ids; `parse_textual_tool_calls` accepts
  `id_prefix`/`start`; `run_tool_loop` normalizes ids across rounds and seeds
  them from `messages=`, so a resumed transcript stays consistent.
- **`round_end` diagnostics.** `run_tool_loop` emits `round_end` with
  `finish_reason`, raw text and parsed tool names, so "the model never called
  the tool" can be diagnosed from `on_event` instead of a custom loop.

### Changed

- **Keyed DI:** `Annotated[T, KEY]` is now the canonical spelling — put the
  `ResourceKey` directly in the metadata. `Annotated[T, FromKey(KEY)]` keeps
  working as the legacy spelling.
- **Docs:** tool service injection (a pydantic model needs `Injected[...]` or a
  keyed `Annotated[T, KEY]`), `NewType` keys, and resuming `run_tool_loop` from
  `ToolLoopResult.messages`.

## [0.36.1] — 2026-12-09

### Added

- **A denser trace Work view.** Span rows show only the triggering event and
  the step that actually ran (`step <name>`, a distinct filterable chip);
  group headers keep the declared contract capped at three chips (`+N`), the
  page has a summary strip (spans/time/LLM/tools/slow/errors) and quick
  filters (`errors`, `slow > 1s`, `llm`, `tools`, `writes`), and group
  headers stay sticky while scrolling.

### Fixed

- **`events_drained`/`event_unmatched` no longer flag normal cleanup.**
  Draining terminal and ambient events (pipeline seeds, terminals, and
  anything a group declares it produces) is silent; only an event type
  outside that contract records an `events_drained` or `event_unmatched`
  decision. `Runtime(drain_expected=[...])` covers app-specific ambient
  types.
- **Deleted artifacts keep their type in the provenance graph.** A delete now
  records the removed artifact's data type (captured before the patch applies),
  so `Summarize`/`Drop` nodes are labeled `Question`/`FinalResponse` instead of
  `artifact`; `final:<uuid>` keeps its qualifier, and deleted nodes carry a
  dashed `deleted` class instead of looking like current artifacts.
- **Long decision details render as a block.** The trace UI uses a wrapping
  `<pre>` for long detail values instead of inline `<code>` in a flex row;
  unmatched-event decisions drop empty `agent/step`, use a neutral badge and
  show qualifier-aware artifact ids (`final:…`, `k8sreport:…`).

### Changed

- **Trace UI uses the canonical wake term.** Contract flow and modal labels say
  `on` instead of `consumes`; the span read list is `Reads / inputs`
  (`AgentContract.consumes` remains the wire field).

## [0.36.0] — 2026-12-09

### Added

- **Provider pacing.** `PacedLLM`/`PacedEmbedder` space call starts at a
  `min_interval` (`0` disables); `LLMSpec`/`EmbeddingSpec` accept
  `min_interval` and apply the wrapper in `build()`/`build_required()`.
  Concurrent calls stay allowed; only their starts are staggered.
- **Configurable retry backoff.** `retry_backoff` (default `0.5` s) is the base
  delay for the existing exponential retry schedule across the
  OpenAI-compatible, Anthropic and Gemini providers; both specs expose it in
  `describe()`.
- **Settings aliases.** `LLMSpec`/`EmbeddingSpec.from_mapping` accept
  `model_name`, `api_token` and `api_token_env` as aliases for `model`,
  `api_key` and `api_key_env`; the canonical key wins.
- **`ToolUseOptions` passthrough.** `ToolUseGroup` accepts the `ToolUse` hooks
  directly (`mode`, `max_observation_chars`, `query_id_of`, `goal_of`,
  `tool_output_redactor`, `native_answer_ok`, `answer_id`/`answer_id_of`,
  `on_event`); `HITLToolGroup` forwards the shared ones and rejects the
  blocking-only ones at construction.
- **`reactifact.chat.SummarizeFn`.** The public type alias for
  `ChatMemory.summarize` and the rolling-digest callback.

### Changed

- **Canonical tool-group import.** `reactifact.group` is documented as the
  single canonical path for `ToolUseGroup`/`HITLToolGroup`; `reactifact.agent`
  remains a deprecated compatibility alias until 1.0.

## [0.35.0] — 2026-12-08

### Breaking

- **The 0.35 authoring cleanup.** `Step.on`, `Pipeline.agent`/`.group`/`.step`
  and the `Group(consumes=...)` keyword are removed; use
  `pipeline.on(...)`, `Group(steps=[...], on=...)` and `StepReaction` for
  per-step reactions. See the [0.35 migration guide](docs/en/migration-0.35.md).
- **`Select.when` predicates receive an `Artifact`.** A predicate such as
  `is_fast_path` now takes `Artifact[TurnIntent]` and reads `.data`, matching
  `Condition`, `Consume.condition` and `StepInvocation`.
- **Templates require `reactifact>=0.35.0`.** The generated projects use the
  canonical `pipeline.on`/`to_application`/`LLMSpec` surface.

### Added

- **Prompt masking at the provider boundary.** `reactifact.masking` adds
  `MaskingLLM`, a provider wrapper that replaces detected PII and dictionary
  terms with reversible `[[KIND:label]]` placeholders before a request leaves
  and restores them in the reply. The wrapper adds one short system hint when a
  request contains placeholders, so the application's prompt stays about its
  task (`placeholder_hint=False` opts out). Deterministic per-scope tokens keep
  the per-call vault proportional to the prompt, not to the dictionary;
  `DictionaryDetector` offers explicit `storage="memory"` (default) and
  `storage="sqlite"` for large or dynamic term sets, and `MaskingPolicy`
  chooses `allow`/`mask`/`block` per kind. Streamed replies are restored across
  chunk boundaries.
- **Provider profiles expose readiness and operational describe fields.**
  `LLMSpec`/`EmbeddingSpec` add `is_configured`; `from_mapping()` returns
  `None` for a key-only profile (no provider/model/base URL). `describe()`
  now includes `configured`, timeout, retry attempts, max tokens, temperature
  and stream usage (LLM) without exposing the API key; only
  `build()`/`build_required()` decide readiness.
- **`TypedSelect` is public.** `Select[T]` now returns `reactifact.TypedSelect`
  / `reactifact.step.TypedSelect` instead of the private builder, with the
  same runtime behavior. `Select.by_field`/`by_fields`/`where` gained overloads
  for the canonical and internal call forms.
- **Trace detail has a contracts panel.** The `contract` action (and a new
  topbar `contracts` button) opens a structured modal built from
  `AgentSpan.contract`: declared consumes/steps/tools, actual step runs, writes
  and skipped decisions. The runtime evidence graph keeps its provenance data
  but now uses the contracts-page Mermaid theme.
- **Wiring snapshots have a published schema.** `WiringReport.schema()` is a
  Draft 2020-12 JSON Schema for `to_dict()`; `to_json()` serializes it and
  `reactifact contracts --schema` prints it without loading a pipeline.
- **Canonical provider setup.** `LLMSpec` gains `from_mapping(...)`,
  `from_env(...)`, `build_required()` and a credential-free `describe()`;
  `provider` is inferred from the base URL when omitted, and `custom` is an
  OpenAI-compatible alias. `RuntimeResources.from_env()` builds LLM, embedder
  and image for demos (missing capabilities stay `None`, `llm=`/`embedder=`/
  `images=` override). Settings-driven apps use one
  `LLMSpec.from_mapping(settings.model_dump(), prefix="llm_").build_required()`
  and `EmbeddingSpec.from_mapping(..., prefix="embedding_")` in their
  `build_resources`, then
  `pipeline.to_application(config=RunConfig(resources=...))`; vendor factories
  and `from_env()` remain low-level escape hatches.
- **`Pipeline.to_application(...)`.** The canonical boundary from the
  `Pipeline` definition to the runtime: it returns the same `Application`
  (`config=`, `validate=`, `strict=`, `resource_types=`), while
  `Application(pipeline, ...)` remains the low-level constructor. Examples and
  docs use `app = pipeline.to_application(...)`.
- **`StepReaction` gives one step its own wake contract inside a group.**
  `Group(steps=[StepReaction(scout, on=Select[Turn]...), ...])` or
  `group.step(step, on=...)` narrows a single step without putting a condition
  back on the `Step`: the group keeps one wake contract (the union of the
  reactions when `on=` is omitted and every step has one), and each step runs
  only when the event matches its own `on=`. A reaction replaces the step's
  implicit typed-input gate, so its typed parameters become pure reads (a
  missing required one is a `MissingInputError`, not a silent skip). The step
  remains pure and reusable in another group with a different reaction.
- **The contracts page shows the wiring.** `ContractReport` carries a derived
  `wiring`, and `/contracts` renders a Wiring card (steps, artifact inventory,
  `!!`/`~` issues) plus an artifact-first Mermaid flow before the existing
  group graph and collapsed contract tree. `/api/contracts` includes `wiring`,
  `/contracts.md` includes `## Wiring`, and `Pipeline.describe()` attaches the
  validated wiring (`Chat.describe()` and plain `describe_contracts()` use the
  inferred one).
- **`Group.produces` and stricter `produces` types.** A group now exposes
  the computed union of its steps' outputs (`group.produces`, declaration
  order, deduplicated), so a group's contract is readable without listing its
  steps. `Step.produces`/`deletes` reject unions and `None` (`Model | None`)
  with a clear message: they are create/delete contracts of model types, and a
  step may return `None` without changing `produces`; `produces=()` remains the
  side-effect-only form.
- **CLI sources can be factories and Pipelines.** `reactifact contracts`,
  `validate`, `graph` and `trace --wiring` accept a ready `Pipeline`/
  `Application`, a list of groups, or a zero-argument `module:build_pipeline`
  factory; `contracts` keeps the Pipeline's seed/answer schemas and validated
  wiring.
- **Postgres traces in the CLI.** `reactifact trace --dsn postgresql://...`
  reads through `PostgresStore`, and `--scope` picks the latest run in one
  workspace. `trace --wiring` works with either SQLite or Postgres.
- **Skills cover the current authoring surface.** The bundled pack now teaches
  return-style changes first (`Answer`/`Ensure`/`Emit`/`Edit`/`Drop`/`Relate`)
  and frames `Effects` as the low-level escape hatch. It also shows when a
  single step only needs `pipeline.on(...)` and when several steps actually
  need a `Group`, alongside
  `pipeline.to_application()`, `pipeline.wiring()`/`why`/`filter`/`diff`/
  `overlay`, `gate=implicit`, `StepReaction`, factories in CLI sources,
  Postgres trace reading and the CI gates. It states that the installed skill
  is the canonical API (read it before the sources), and documents which skill
  directory each agent reads.
- **Migration hints for removed wiring names.** `Group(consumes=...)` now
  raises a message pointing to `on=`, and `Pipeline.agent`/`.group`/`.step`
  raise a message pointing to `Pipeline.on(...)`/`Group(steps=[...])`.
  `Agent`, `pipeline_agents` and `wakes=` are documented as compatibility/
  advanced aliases for new code.
- **Implicit gates are visible.** `gate_source="implicit"` and
  `gate=implicit` mark steps whose typed readiness still gates execution, so
  the model no longer contradicts "annotations are inputs".
- **CI gates for validation and wiring drift.** `ValidationReport.to_dict()`/
  `to_json()` back `reactifact validate --strict`, `--max-warnings N` and
  `--format json`; `reactifact contracts --snapshot PATH` writes a wiring
  snapshot, and `--diff PATH --fail-on-drift` fails on topology changes.
- **Wiring overlay includes skip reasons.** `WiringReport.overlay(trace)` now
  carries `skipped` reasons from trace decisions (including the new
  `skipped_gate` for event mismatch/missing input/stale event);
  `reactifact trace ... --wiring MODULE` prints the overlay (JSON with
  `--format json`).
- **`gate_source` in wiring.** Gate values show their origin (`reaction`,
  `select`, or `branch`), and `StepWiring.to_dict()` exposes the field.
- **`Pipeline.branch(key=...)` is typed.** `on: type[T]` binds `key` to
  `Callable[[T], Case]`, so mypy catches `data` vs `Artifact` mistakes.
- **`Select.when` is a constructor, not a chainer.** `Select.when(pred)` and
  `Select[T].when(pred)` are typed classmethods; calling `.when(...)` on an
  existing `Select` now raises with guidance to use `where`/`by_fields`.
  This removes the silent "replace the previous condition" trap and makes
  `Select[T].when` visible to mypy.
- **`Consume[T]` is generic.** `Consume(Doc, condition=lambda artifact: ...)`
  types `condition` as `Callable[[Artifact[Doc]], bool]`; `by_field`/
  `by_status` and lifecycle factories preserve the type.
- **Optional reads are `read_guard`s, not cycles.** Cycle detection now
  considers the group wake/gate and required scalar reads only; optional
  (`T | None`) and collection reads still count as dependencies for
  `unknown_input`/`dead_output`, but no longer create false self-cycles.
- **`Select.required` is first-class.** Explicit `select=` no longer forces
  `required=False`; a read that is part of `group.on` is shown as required,
  and `_explicit_inputs` only controls gate/presence semantics. Artifact
  tables get a separate `flag` column instead of mixing `~` into the role.
- **Typed tool options and `Pipeline.on` overloads.** `ToolUseGroup`/
  `HITLToolGroup` accept `**kwargs: Unpack[ToolUseOptions]`, so IDEs/mypy see
  `follow_steps`, `tool_on`, `finish_on`, `tool_name`, and the rest;
  `Pipeline.on` returns `Group` for a step/group and `list[Group]` for a
  fragment.
- **Cached wiring and topology tools.** `Pipeline.wiring(validate=True)` is
  cached after `to_application()`; `WiringReport` gains `filter(group=,
  artifact=)`, `diff(previous)`, `overlay(trace)` and a `schema_version` in
  `to_dict()`. `contracts --format table` accepts `--group`/`--artifact`.
- **`Pipeline.wiring()` / `Pipeline.artifacts()`.** A reading view of the
  declarations: one row per step (`wake`, `gate`, `reads`, `produces`,
  `deletes`, `scope`) plus an artifact inventory with
  `seed`/`internal`/`terminal` roles and the groups that produce/consume each
  type. Reads use `T`/`T?`/`T[]` markers; branch cases are inline
  (`ResearchTurn[case=answerable]`, `gate=branch:answerable`).
  `wiring(validate=True)` (default) marks `!!`/`~` issues;
  `wiring().why(step)`, `wiring().artifact(name)` and
  `wiring().to_mermaid()` are the targeted queries and the artifact-first
  flow. `Step.signature()` gives the compact `name: reads -> produces` form,
  and `reactifact contracts ... --format table` prints the table from the CLI.
  Derived from the wiring; nothing new to declare.
- **`Select` covers the authoring wake surface.** `Select[T].debounce()`,
  `.read_only()`, `.absent(U, key=...)` and `.subclasses()` join the existing
  `by_field`/`by_status`/`where`/lifecycle/idempotent/join forms, so examples
  and docs author wake-ups with `Select`/`on=`; `Consume` remains an advanced
  runtime spec and compatibility import. `Select[T]` is the canonical spelling;
  `Select(Type)` is no longer supported; the type belongs in `Select[T]`.
- **Custom tool steps for `ToolUseGroup`.** `tool_step=ToolUse(...)` /
  `tool_step=ToolUseHITL(...)` accepts a preconfigured step, so advanced hooks
  (`mode`, `answer_id`, `query_id_of`, redactors, event handlers, …) do not
  require dropping to the raw `ToolUse` step.
- **Chat progress filtering by event data.** `Chat(..., status_filter=...)`
  filters `ProgressEvent`s after `status_kinds`; callers can show only the
  progress for one `agent` or `tool` instead of every service announcement.

### Changed

- **Explicit self-wake is reported.** `validate_contracts`/`Pipeline.validate`
  add a `self_wake` warning when an explicit `Group(on=T)` can produce `T`
  from an ungated step; `allow_cycles=[T]` suppresses it. `Group.wake_source`
  exposes whether the contract is `explicit`, `reaction`, `steps` or `none`.
- **Cycle validation uses step-level edges.** A group that produces an
  artifact and has another step reacting to it no longer shows a false
  `TurnIntent -> TurnIntent`/`FinalResponse -> FinalResponse` cycle; real
  producer/consumer loops are still reported.

- **Templates follow the current authoring surface.** The `agent`, `daemon` and
  `fastapi_chat` scaffolds use `pipeline.on(...)` for a single step,
  `pipeline.to_application()` for the runtime and one module-level `pipeline`
  so `validate`, `contracts` and `trace --wiring` inspect the real definition.
  The FastAPI template builds the runtime and the contracts page from the same
  pipeline, and the daemon owns one `Application` for the whole loop.
- **The demo uses the canonical app boundary.** `reactifact demo` now builds
  through `PIPELINE.to_application()`, derives its step outputs from return
  annotations, and prints the `contracts` command next to replay. The answer
  links `derived_from` the question (and `supported_by` the variance, spend,
  budget and policy), so the provenance graph has no isolated seed nodes. The
  `demo --web` walkthrough GIF was re-recorded with the wiring-aware contracts
  page and the current trace dashboard.
- **One explicit LLM profile in the templates.** The duplicated preset tables
  and `build_llm` branches are gone: `APP_LLM_BASE_URL` + `APP_LLM_MODEL` +
  `APP_LLM_API_KEY` build an OpenAI-compatible, OpenRouter or Ollama provider
  through `LLMSpec.from_mapping` and the public provider layer, with an empty
  profile meaning offline.
- **`reactifact new` names the project after its directory.** The generated
  `pyproject.toml` and README no longer keep the template name; cache and
  generated directories are skipped, and the FastAPI template installs its
  subpackages.

- **`Group` is the canonical scheduling unit; `Agent` stays as an alias.**
  `reactifact.group` is the canonical package and `Group`,
  `ToolUseGroup`, `HITLToolGroup` the canonical names; `Agent`,
  `ToolUseAgent`, `HITLToolAgent` and `reactifact.agent` remain importable
  compatibility aliases. `Pipeline.on(trigger, unit)` is the canonical wiring
  call and takes exactly one `Step`, `Group` or fragment; `on=` accepts an
  artifact type, a `Select[T]` filter or an advanced `Consume`. `Pipeline.step`,
  `Pipeline.group` and `Pipeline.agent` were removed (use `Pipeline.on`),
  `Pipeline.mount` mounts already-wired groups/sub-pipelines, and
  `Pipeline.branch`/`Pipeline.stage` keep their roles. `Pipeline.groups` mirrors
  `Pipeline.agents`. Examples, docs and skills use the canonical names.
- **`Pipeline.branch` cases accept raw steps.** A case value may be a `Group`,
  a raw `Step` or a sequence of either; a `Step` is wrapped in a group that
  reacts to the branch event.
- **`Group` takes `on=` only.** The `consumes=` constructor keyword was removed;
  read the wake contract from `group.on`. Internal traces/contracts still expose
  their `consumes` schema field.
- **`Step` / `@step` no longer accept `reads=`/`needs=`.** Declare typed inputs
  in `run(...)`, or use `select=` for an explicit low-level input contract.
  `Step.on` remains removed.
- **`Select.when` / `When` receive the `Artifact` wrapper.** This matches
  `Condition` and `Consume.condition`; `by_fields` stays the declarative path.
- **`pipeline.on(trigger, unit)` is no longer variadic.** Several steps share
  a group only through an explicit `Group(steps=[...], on=...)`.
- **A dead step is a validation error.** In a group with an explicit `on=`, a
  step whose gated inputs (or `StepReaction`) can never match the wake set is
  reported as an error `step_unreachable`, not a warning; a reaction whose
  types only partly match the wake set warns as `step_gate_not_in_on`. A step
  without a reaction keeps the reactive default: its required typed inputs
  narrow the event and keep it waiting until they exist; a reaction makes them
  pure reads.
- **A raw `Step` in `Pipeline.branch` is gated only by the branch event.**
  Its typed parameters no longer leak into the agent's wake set; a `Group`
  case keeps its own downstream triggers.
- **`ToolUseGroup` takes `follow_steps=`, `tool_on=` and `finish_on=`.**
  `steps=` is rejected, `name=` is a display label (the tool step keeps its
  `tool_name`/own name for the `ToolAnswer.agent` filter), and
  `follow_consumes=` was renamed to `finish_on=`.
- **`Consume`/`IdempotentConsume` are advanced imports.** They are no longer
  in `reactifact.__all__`; import them from `reactifact.consume`. Authoring
  code uses `Select`/`on=`.
- **Predicate callables have one pinned contract.** `When`, `Select.when`,
  `Condition.predicate` and `Consume.condition` receive the `Artifact` wrapper;
  `Pipeline.branch`'s `key=` receives the model data (it is a router, not a
  predicate). Contract tests pin both.
- **`Step.on` was removed.** A step is a pure transformation; its wake contract
  belongs to `Pipeline.on(trigger, step)`. Typed inputs remain reads and are
  checked for availability; collections/optional inputs do not gate.
- **`groups` is the canonical name on `Pipeline`/`Application`/`Runtime`.**
  `Pipeline.groups`, `Application.groups`, `Runtime.groups` and
  `Stage.groups` are the primary spellings; `agents` remains a compatibility
  alias. A pipeline fragment implements `pipeline_groups(name=, consumes=)`
  (`pipeline_agents` is still accepted as a fallback). Internal collections
  and type hints use `Group`.
- **`Runtime(groups=...)` is the canonical runtime parameter.**
  `Runtime(groups=[...])` replaces `Runtime(agents=[...])` in the common
  case; `agents=` remains an alias, and passing both is an error.
- **Tool injection now follows the step rules.** A plain class is injected;
  `Service | None` is an optional injected collaborator; optional pydantic
  models remain model arguments.
- **`ToolUseGroup` docs/skills** cover `tool_step=`, the `:tool`/`:finish`
  split, and the optional tool-collaborator rule.

### Fixed

- **`DictionaryDetector` fails closed on load.** A failed build (a limit or a
  bad term) now poisons the detector instead of leaving a partially loaded one
  that would silently mask less; sqlite storage rolls the whole load back and
  re-reads its existing term count on reopen. `MaskingLLM.close_detectors`
  (default on) closes owned detectors — including sqlite stores — on `aclose()`.
- **Optional tool collaborators stay out of the JSON schema.** A tool parameter
  such as `KnowledgeSource | None` is now treated like an optional step
  dependency: it is injected from `RuntimeResources` when present and resolves
  to `None` when absent, instead of being sent to the model as an argument.

## [0.34.0] — 2026-12-06

### Added

- **Workspace-scoped applications and traces.** `RunConfig.workspace_id`
  stamps a stable scope on every run; `Application`/`Chat` pass it to
  `Runtime(trace_scope=...)`. `create_trace_router(store, scope=...)` binds a
  dashboard to one workspace (list/export/sessions filter, foreign detail ids
  return 404), while `scope=None` keeps the unscoped admin view.
  `reactifact.web.create_workspace_app` + `Workspace` mount several
  `Application`s under URL prefixes with one shared `TraceStore`/`PostgresStore`
  and optional `AdminRoutes`.
- **Per-scope trace operations.** `TraceStore`/`PostgresStore` expose
  `scopes()`, `scope_stats()` and `prune(scope=...)`, and both create an index
  on `(scope, started_at)`.
- **`examples/workspaces`.** Two LLM domains (`research`, `ops`) in one process,
  one shared trace store, scoped dashboards and an optional admin view.
- **`Select.by_fields(...)`.** A field mapping builds one declarative
  `Condition`: plain values mean equality, and `("!=", value)`, `("in", [...])`,
  `("not_in", [...])` and `("exists", bool)` add operators. It works in
  `Annotated[T, ...]` and as `Select[T].by_fields(...)` for `Step.on`.
- **`Select[T].idempotent(Key)` on a reaction.** Keeps `T` as the observed
  trigger type and uses the `ArtifactKey` only as the target-id gate; the
  classmethod `Select.idempotent(Key)` remains the annotated-read form.
- **`ToolUseAgent(follow_steps=..., follow_consumes=...)`.** Names the finish
  phase explicitly. It expands to a `:tool` agent plus a `:finish` agent that
  consumes `ToolAnswer` (and any extra `follow_consumes`); `steps=` remains a
  compatibility alias.
- **Public resource-factory types.** `ResourcesFactory` and `ResourcesSpec` are
  exported from `reactifact`; `RunConfig.resources` is typed as
  `ResourcesSpec`.
- **Typed `TurnContext` assistant.** `TurnFacts[Assistant]` and
  `TurnContextStep[Payload, Assistant]` type `facts.previous_answer` as
  `Artifact[Assistant] | None`; `Assistant` defaults to `Any`, so existing
  `TurnContextStep[Payload]` usage still works.

### Changed

- **Trace-store ownership.** `Application` now closes only a store it created
  (`traces=True` or a path). A `TraceStore`/`PostgresStore` instance passed via
  `RunConfig.traces` is borrowed, so several apps can share one store; the
  caller or `create_workspace_app` owns its lifecycle. `TraceStore.close()` is
  idempotent and the store supports `with`/`async with`.
- **Application resource ownership is documented.** `RunConfig.lifespan` and
  `RunConfig.resources` are explicitly described as separate scopes, not
  layers. Shared process services belong in the transport lifespan and are
  captured by a per-turn factory closure; `Chat` gets no ad-hoc attributes.
- **Tool-loop docs and skills describe the `:tool` / `:finish` split**, the
  one-agent raw `ToolUse` pattern, and when `follow_consumes` is needed.

## [0.33.1] — 2026-12-03

### Fixed

- **Traces favicon in the wheel.** `reactifact/tracing/templates/favicon.svg`
  is now included in package data, so `/traces/assets/favicon.svg` no longer
  raises `FileNotFoundError` in an installed distribution.

## [0.33.0] — 2026-12-02

### Added

- **`Step.on` as the step reaction contract.** `on = Model` is the canonical
  form; `on = Select[T]` adds a condition/lifecycle, a tuple is OR, and
  `Join(...)` is an AND across correlated types. Other typed parameters are
  ordinary reads.
- **`Select` is new in 0.33** (it replaces the 0.32 `Need`/`Read` surface).
- **`Select[T]` for standalone filters.** `Select[Doc]` is equivalent to
  `on = Doc`; `Select[Doc].by_field(...)`, `.on_create()` and `.when(...)`
  narrow the reaction. `Select` on a parameter only chooses which artifact the
  parameter reads.
- **`Join(...)` for correlated AND.** `Join(Select[A]..., Select[B]...,
  key=...)` waits for every part of one key and resolves joined typed
  parameters from that trigger group.
- **`Agent.as_units()`.** The expansion form used by `Runtime` and
  `Pipeline.mount`; `Agent.agents()` remains a compatibility alias.
- **`StepContract.on`.** Contracts, JSON, HTML and Markdown now show a step's
  own reaction separately from its reads/consumes.
- **Zero-arg resource factories.** `RunConfig.resources` accepts
  `lambda: RuntimeResources()` as well as the `ResourceContext` form.
- **`ScenarioLab(Application)`.** The app owns pipeline, stages, resources,
  budget and concurrency; the lab keeps `mode=`/record-replay, isolation and
  fault injection. `scenario_lab` takes an `Application` too.
- **Interaction instructions.** `Ask`/`Act`/`Resume` create HITL/outbox
  artifacts from a step; `QuestionKind` names the framework-defined question
  kinds; returned `Handle[T]` values infer their created type.

### Changed

- **Typed inputs are the authoring model.** `produces` is inferred from the
  return annotation (`T`, `T | None`, tuples, `Emit[T]`, `Ensure[T]`);
  `Edit`/`Drop`/`Relate` infer no creates. `Step(Foo)`/`@step(Foo)` remain for
  programmatic/decorator output declarations, not as the preferred class form.
- **Recipe constructors use `select=`.** `TurnContextStep`,
  `RollingDigestSummarizer`, `SeedRequest`, `StatusMachine` and cleanup
  recipes take `Select` metadata directly; legacy `reads=`/`needs=` spellings
  remain compatibility aliases where supported.
- **Contracts and traces name agents.** UI labels and ContractReport use
  agents/steps; `AgentSpan`/`AgentContract` remain the trace schema names.
- **Trace columns keep the newest session question.** A multi-span run may
  re-read older messages; duplicate refs are de-duplicated before the column
  index is applied, so `scope="session"` selects the newest message as of that
  run.

### Breaking

- **`Step[T]` removed.** Use `class X(Step)` with `produces=(Foo,)` or
  `run() -> Foo`.
- **`Latest[T]` removed.** Use the typing-friendly `Annotated[T, Latest()]`;
  plain typed reads plus `Step.on` cover the common ambient case.
- **`Read` / `ReadSpec` replaced by `Select` / `SelectSpec`.** `Step.on` owns
  the reaction, typed parameters are reads, and `Annotated[T, Latest()]` is the
  non-input ambient read.
- **`Binding` is gone.** `Agent` is the single group: it owns steps, policy and
  `consumes`. The old `reactifact.agent` package and `@agent` decorator are
  gone; import `Agent` from `reactifact` or `reactifact.agent`.
- **`pipeline.bind` removed.** Use `Pipeline.agent(...)` or
  `Pipeline.mount(...)`.
- **`Pipeline.mount(Agent(steps=...))` requires `consumes=`.** Raw `Step`
  attachments may still derive triggers; trigger derivation remains available
  for the low-level `Runtime(steps=...)`/`Agent(steps=...)` constructor.
- **`Step(reads=/needs=)` compatibility forms are legacy.** Typed parameters
  and `select=` are the canonical input declaration.
- **Tool loops use Agent names.** `ToolUseAgent` and `HITLToolAgent` replace
  `LLMAgent`/`HITLLMAgent`; `reactifact.llm_agent` is gone.
- **`ScenarioLab` no longer accepts agents/resources/budget directly.** Build
  an `Application` with `RunConfig` first.

### Fixed

- **Session-scoped trace questions on multi-span runs.** Duplicate artifact
  refs no longer make `Question` fall back to an older message in the same
  turn.
- **Repair example trace columns.** The `Question` column now shows the latest
  message as of each run instead of the session's first message.

### Removed

- `Step[T]`, `Latest[T]`, `Read`, `ReadSpec`, `pipeline.bind`, `Binding`,
  `LLMAgent`, `HITLLMAgent`, `StructuredGenerateAgent`, `Human`, `Outbox`.

## [0.32.0] — 2026-11-30

### Added

- **Staged-turn event draining and a post-turn hook.** A completed staged turn
  drops pending events no agent can consume; `RunConfig(
  drain_unmatched_events=False)` keeps them for debugging.
  `RunConfig(post_turn=...)` runs once after the schedule and before the final
  save, replacing `reply`-hook cleanup.
- **`TurnContextStep` ids and cleanup.** `id_prefix=`/`id_of=` customize the
  per-turn artifact id; `cleanup(terminal, scope=...)` returns a ready
  `CleanupPlan`; `scratch=True` lets validation warn about an uncleaned
  per-turn artifact.
- **Keyed typed DI.** `Annotated[T, FromKey(KEY)]` injects a `ResourceKey`
  value in steps and tools (including `list[...]`, callables and scalars);
  `RuntimeResources` itself is injectable for several keys in one body.
  `FromKey` parameters are excluded from `reads` and tool JSON schemas.
- **Validation resources and staged diagnostics.** `Pipeline.validate`/
  `Application` accept `resource_types=` and auto-pick `RuntimeResources`
  registered types. Staged definitions warn on backwards-only edges
  (`staged_dead_edge`); `scratch=True` artifacts warn when uncleaned.
- **Provider-only `native_complete`.** Accepts `Context`, `RuntimeResources`,
  an `LLMProvider`, or `None`; only the provider is used.

### Breaking

- **Memory callbacks receive `RuntimeResources`.** `WindowSummarizer`,
  `RollingDigestSummarizer`, `llm_summarizer`, `llm_digest_summarizer` and
  `ChatMemory.summarize` no longer take `Context`; use `resources.llm` or
  another registered value. `RuntimeResources` is injectable directly.

### Changed

- **Required services fail loudly.** A plain service parameter (`llm: LLMProvider`,
  a client, a protocol) that is not registered now raises `MissingResourceError`
  instead of falling through to the trigger artifact. `T | None` keeps the
  honest optional-`None` behavior.

## [0.31.0] — 2026-11-30

### Added

- **Stable `ToolAnswer` ids.** `ToolUse`/`ToolUseHITL` accept
  `answer_id=str | ArtifactKey[ToolAnswer]` and
  `answer_id_of(trigger, query_id)`. The answer is written with
  `create_once`, so a repeated run for the same turn does not create a
  duplicate. Passing both parameters raises `TypeError`.
- **Tool-loop event stream.** `on_event(name, payload)` reports
  `round_start`, `tool_call`, `tool_result` and `final` in both the JSON and
  native loops. Native progress still goes to `Context.announce`, and the
  `@tool(progress=...)` status is emitted once, not twice.
- **Turn context additions.** `TurnContext` gains `query_id` and
  `previous_history`; `TurnContextStep(include_current=False)` excludes the
  current message from `history`; `TurnContextStep[Payload]` is generic for a
  domain payload.
- **`Scope(..., aliases=(...))`.** Accepts a renamed correlation field (for
  example `Scope("query_id", aliases=("turn_id",))`), with the primary field
  taking precedence and a warning when the alias is used.
- **Read introspection and declarative conditions.** `Read.describe()` returns
  a structured `ReadSpec` (`kind`, `events`, `read_only`, `condition`,
  `condition_data`); contracts expose the same read set per step and render
  real condition text instead of `<lambda>`. `Read.by_field`/`by_status` now
  build a `Condition` tree (`equals`, `in_`, `exists`, `all_of`, `any_of`,
  `not_`) instead of an opaque lambda; plain callables and `where()` remain.
- **Enum branch cases.** `Pipeline.branch` accepts `str` or members of one
  `Enum` for `cases`/`default`; a key may return the member or its `.value`,
  and contracts, JSON, HTML and Mermaid labels use `.value`.
- **Cleanup composition.** `CleanupStep` is the typed delete-only base;
  `CleanupPlan(terminal, scoped=(...), keyed=(...), scope=...)` combines
  scoped and `ArtifactKey`-based cleanup in one step with honest `deletes=`.
- **Read-only session inspection.** `await chat.session(id)` returns a
  `SessionView` with `.context` and `.checkpoints()` for tests and
  diagnostics, without invoking the per-turn resource factory.
- **Application-owned lifespan.** A `Chat` created from
  `app.chat()` inherits the `Application` lifecycle: enter `async with app`
  (or the FastAPI lifespan), not `async with chat`. A raw `Chat` with its own
  `RunConfig.lifespan` still owns its own context manager.

### Changed

- `StepContract` JSON now includes a `reads` array per step (the full input
  set, including read-only inputs), and condition text renders as
  `status == 'ready'` instead of `<lambda>`.
- A `Chat` created by `app.chat()` follows the owning `Application` lifecycle;
  `async with chat` still works, but `async with app` (or the FastAPI lifespan)
  is the canonical form.
- `TurnFacts.query_id` and `TurnFacts.previous_history` are appended with
  defaults, so existing positional construction keeps working.

### Fixed

- `app.chat()` applies `Application.override()` resources to the inherited
  runtime resources, matching `Application.run_context`.

## [0.30.0] — 2026-11-29

0.30 closes the 0.x authoring surface: `Pipeline` is both the definition and
the static contract, `Application` is the runnable app, `Chat` takes a
pipeline, and `Runtime` stays the low-level engine.

### Breaking

- **`Pipeline` is definition-only; `Application(pipeline)` is the app.**
  In 0.25.1 `Pipeline` mixed authoring and execution. `Pipeline` now owns the
  static contract and wiring (`bind`/`mount`/`add`/`branch`/`stage`);
  `Application(pipeline)` validates it, freezes the wiring, and runs it.
  `Pipeline.run`/`arun`/`astream` and the runtime settings (`resources`,
  `llm`, `budget`, `tracer`, `max_concurrency`, `isolate_errors`,
  `on_agent_error`, `lifespan`, `traces`, `trace_sample`) move to
  `Application`/`RunConfig`; `steps=`, `groups=` and direct execution on
  `Pipeline` are gone. `Pipeline.validate`/`describe` remain on the definition,
  and `Application` delegates them.
- **`RunConfig.llm` is gone, and `Chat(resources=...)` is gone.** Providers are
  dependencies: set them in `RuntimeResources` (`RunConfig(resources=...)`) or
  return them from a `resources` factory taking a `ResourceContext`. `Chat`
  reads resources from its `RunConfig` only. `Application.daemon(...)` is
  the canonical scheduler entry point; `Application.aclose()` closes resources
  the app owns, including per-run factory results.
- **`StepGroup` is now `Agent` + `Binding`.** `StepGroup`, `create_step_group`,
  `groups=`, `StepGroupSpan`, `StepGroup.consumes` and the
  `StepGroup.produces` alias are removed. A pure `Agent` owns steps/policy; a
  `Binding` owns `consumes`/triggers; `Pipeline.bind`/`mount`/`add` creates
  them.
- **`Runtime` is low-level.** It is no longer a top-level export; import it
  from `reactifact.runtime`. `Runtime(pipeline=...)` takes a `Pipeline`;
  explicit scheduling units go through `Runtime(bindings=...)`.
  `Runtime(groups=...)` is gone; `Runtime(steps=/agents=...)` remain the raw
  shortcuts.
- **`Chat` takes a pipeline.** `Chat(steps=..., groups=..., seed_type=...,
  answer_type=..., resources=..., llm=..., budget=..., tracer=...)` is replaced
  by `Chat(pipeline=...)`; the pipeline owns the types/nodes and `RunConfig`
  owns runtime settings. `ChatAssistant` is now the internal `_ChatEngine`
  (not public); `create_chat_router` takes a `Chat`, and
  `quick.chat_agent(pipeline, ...)` follows the same rule.
- **`Step`/agent contract cleanup.** `Step.consumes`, `StepGroup.consumes`,
  `@step(consumes=...)`, the `Wakes` annotation and `StepGroup.produces` are
  gone; a step owns `reads`, wiring owns `consumes`, and typed inputs missing
  from explicit `reads=` are read-only. `Route`/`RouteCase` move to the
  pipeline branch API.
- **Legacy aliases and lifecycle classes are gone.** Use
  `Consume.on_create`/`on_update`/`on_stale`/`on_delete`; `OnCreate`,
  `OnUpdate`, `OnDelete` and `OnStale` are no longer exported. `StepCall` is
  `StepInvocation`; `reactifact.commit.Read`, `ProduceRun`,
  `MemoryStore.remember_after_commit`/`remember_from`, and the
  `ReflectionLoop`/`PlanExecute` `.group()`/`.consumes()` aliases are removed.
- **Tool-loop APIs changed.** `run_tool_loop(messages=..., on_tool_calls=...)`
  accepts a prepared transcript and a round callback;
  `ToolUse`/`ToolUseHITL` accept `query_id_of`, `goal_of`,
  `tool_output_redactor`, and blocking `ToolUse` also `native_answer_ok`.
  Redaction runs in `_run_tool`, so HITL tool output is redacted too.
- **Recipe-owned read contracts.** Cleanup recipes take `reads=`/`deletes=`,
  default to `Read.on_create(...)`, and declare `produces=()` instead of
  claiming the terminal artifact; `RollingDigestSummarizer` accepts `reads=`.

### Added

- **`Application.runtime(context)` / `run_context()` / `arun_context()` /
  `astream_context()`.** Bind the app config to an existing `Context` (a
  restored session, several seeded artifacts, streaming) without importing
  `Runtime`. Context resources stay authoritative; a missing `llm` is filled
  from `config=` and `override()` fakes apply. `runtime()` forwards `Runtime`
  keywords such as `session=`, `dispatcher=`, `scheduler=`.
- **`app.override()` applies to every entry point.** `Application.overrides`
  exposes the mapping; `Chat(pipeline=app)`/`app.chat()` apply the same fakes to
  their resolved resources. `quick.chat_agent(app, ...)` merges `llm=`,
  `resources=`, `budget=` and `tracer=` into the app config instead of
  replacing it.
- **Refusals in chat.** `Chat` turns a `GuardrailViolation`,
  `AuthorizationError` or `QuotaExceeded` into a terminal
  `{"reply": "Request refused…", "waiting": false}` instead of the generic
  fallback. `Chat(trace_store=...)` borrows a caller-owned store, and
  `quick.chat_agent(app, ...)` keeps sharing the app's trace store when it
  only overrides budget/tracer.
- **`Chat(pipeline=app)` / `app.chat()`.** Shares the app's validation, tracer
  and trace store; `Chat.describe(with_memory=...)` and
  `.validate(with_memory=...)` expose or exclude Chat-owned memory bindings.
  `Chat` exposes read-only `budget`, `resources`, `turn_schedule`, `memory`
  and `memory_bindings`.
- **`RuntimeResources.registered_types`.** Registered type keys are available
  for validation; `Chat(resource_types=...)` covers callable
  `RunConfig.resources` factories.
- **`ResourceContext` and `Application.daemon()`.** A resources factory
  receives `session_id`, the typed `CurrentRequest`, and the daemon tick;
  `await app.daemon(seed_source=...).serve()` is the documented scheduler path.
  `RuntimeResources.aclose()` is idempotent.
- **`reactifact.testing.run_bindings` / `arun_bindings`.** Run explicit
  bindings on a pre-seeded `Context` and return the used `Runtime`.
- **`Runtime.decisions`.** Read-only explainability buffer for the current run.
- **Stage and branch authoring.** `Pipeline.stage(...)` and
  `Stage(wake=...)` add ordered barriers; the turn schedule is derived (staged
  when stages exist, reactive otherwise). `Pipeline.branch(on=..., key=...,
  cases=..., default=...)` gates routing, and branch metadata appears in
  `ContractReport`/JSON/Markdown/HTML and mermaid. `Route`/`RouteCase` are
  replaced by the branch API; multiple producers are normal, so
  `ambiguous_producer` is gone.
- **`SeedRequest` and `KeyedCleanup` recipes.** Request-to-artifact seeding and
  scratch-artifact cleanup addressed by `ArtifactKey`.
- **Invocation identity and idempotency.** `Invocation` on runs/chat turns,
  `InvocationStore`, `MetricsInvocationObserver`, and HTTP
  `Idempotency-Key` replay/409/422 behavior on `create_pipeline_router`.
- **`ArtifactKey` for stable typed ids.** Use it with `Ensure`/`Emit`/
  `Context.create` or `Read.idempotent`.
- **`Guard` for step run conditions.** Two-phase `pre`/`post` checks;
  `Guard.idempotent`, `field`, `ready`, `has`, `all/any/not_`, `custom`.
- **Decision traces.** `RunTrace.decisions` records skipped guards/missing
  inputs, unmatched events, stage transitions, fallback and outcomes;
  `trace --why` and the dashboard render them.
- **`reactifact.pipeline` package.** Definitions, schedules and wiring are
  split into focused modules; `Application` and `RunConfig` live at the
  top level. `reactifact.scheduler` remains the adaptive work-ordering policy.
- **High-level memory verbs.** `MemoryStore.remember`/`recall`/
  `remember_artifact` and post-commit `remember_later`.
- **Keyword tool agents and class-style agents.** `LLMAgent`/`HITLLMAgent`
  accept system/tools/limits directly; `@step` methods on `Agent` subclasses
  bind to the instance.

### Changed

- **`Pipeline.agents` and `Pipeline.bindings` are different views.**
  `agents` is the pure work-unit list; `bindings` is the wiring that
  `Runtime`/`Chat` dispatch. `validate_contracts` and `describe_contracts`
  read bindings for wake contracts.
- **Examples, templates, docs and skills use the final model and canonical
  app path.** Pure agents, `Binding`s, `Pipeline` wiring, `Application`
  and `RunConfig`; `app = Application(pipeline)` with `app.run/chat/runtime`, and
  `.bind()` for one-agent wiring. The devops/repair/knowledge apps and the
  starter/daemon/FastAPI templates are migrated.
- **`Chat` accepts `config=RunConfig(...)`** for resources, budget, tracing,
  concurrency and error policy; the internal engine receives the resolved
  settings.
- **CLI and daemon templates.** `[tool.reactifact]` rejects unknown keys and
  points the legacy `groups` key at `agents`; `check --verbose` prints warning
  details. The daemon template executes an `Application` via `RunConfig`.
- **Recipe composition is step-first.** `ApprovalFlow` is a step list;
  `StatusMachine` is a step; `Router`/`ApprovalGate` expose `.produce()`.
  Bind them with `Binding`/`Pipeline.bind`; `.agent()` helpers are removed.
- **Agent-first example layout.** Capabilities live in `agents/`; one-step
  agents use `@agent`, multi-step internals use `_steps`/`_stages`.

### Fixed

- **Invocation claims are event-loop-safe and atomic.** Per-loop locks and
  atomic `KVBackend.set_if_absent` prevent cross-loop errors and double claims;
  chat keys are session-scoped and stale claims are fenced/reclaimable.
- **Providers live in `RuntimeResources`.** `RunConfig` no longer has a
  separate `llm` field; app-wide providers go in `RunConfig.resources`, and a
  `RunConfig.resources` factory receives a `ResourceContext`.
- **Uncovered runtime agents run in a tail stage.** Bindings not named by a
  stage (including ChatMemory) run in a final `extras` stage; coverage is by
  name, and repeated staged runs stay quiescent.
- **Staged validation deduplicates agents.** The same agent in two stages no
  longer triggers a false `duplicate_agent`.
- **Decision text is redacted.** `RunTrace.decisions` goes through
  `RuntimeResources.redactor`; `Guard.field` does not echo values.
- **`RunTrace` stores invocation fields** (`invocation_id`, scope,
  idempotency key) in SQLite/Postgres and `trace --why`.
- **`ChatMemory` is validated at construction** and `keep=...` above the digest
  trigger works; config errors raise `ChatConfigError` instead of becoming a
  fallback reply.
- **Contract validation counts read-only step inputs** for
  `unknown_input`/`dead_output`/cycles; only wake types drive
  `never_scheduled`/`unreachable`.
- **Removed step attributes fail loudly.** `consumes`, `reacts_to` and
  `also_creates` on a `Step` raise with the 0.30 replacement.

## [0.25.1] — 2026-11-27

### Fixed

- **`Route` wrappers preserve group metadata.** `Route.groups()` now carries the
  inner group's `consumes` (including conditions), `capabilities`,
  `concurrency_limit` and fallback policy. This stops
  `validate_contracts` from reporting false `dead_output`/`unreachable`
  warnings for groups whose inputs are declared at the group level, keeps
  routed input collection/provenance aligned with the inner group, and
  preserves fallback behavior on routed cases.

## [0.25.0] — 2026-11-27

### Breaking

- **`EmbeddingSource` removed.** The core no longer ships a vector `Source`.
  Use the optional `reactifact.knowledge` pipeline (`KnowledgePipeline` +
  `IndexSource`) or implement a custom `Source.asearch`. `FileSystemSource`,
  `CSVSource` and `WebSource` remain. This removal has no separate deprecation
  release — 0.25 is a deliberate exception to the one-minor window, like 0.24's
  `consume()`; see [migration-0.25](docs/en/migration-0.25.md).
- **Tool-module compatibility shims removed.** `reactifact.tool_use`,
  `reactifact.native_tool_use` and `reactifact.agent_tool` are gone after the
  0.20–0.24 compatibility window; import from `reactifact.tools.use`,
  `reactifact.tools.native` and `reactifact.tools.agent`. Persisted type ids
  that still name the removed modules (e.g. `reactifact.tool_use.ToolAnswer`,
  `reactifact.agent_tool.SubTask`) keep resolving through
  `reactifact.types.resolve`.

### Added

- **Step-level `scope=`.** `Step(..., scope=...)` and `@step(..., scope=...)`
  now set the correlation scope without a class attribute; an explicit argument
  still overrides the class default. The same scope drives typed inputs,
  `related()` and `scope_value`.
- **Cross-turn history.** `Annotated[list[Artifact[T]], Unscoped()]` (and
  `Annotated[Latest[T], Unscoped()]`) reads a type across every turn instead of
  only the trigger's scope. Combine with `Wakes(False)` when history is a read,
  not a wake reason; `list[T]` returns data, `list[Artifact[T]]` returns handles.
- **`TurnContextStep` recipe.** `reactifact.recipes.conversation` gained
  `TurnContext`, `TurnContextStep`, `TurnFacts` and `looks_like_follow_up`: one
  artifact per user turn with the current/previous query, bounded history,
  rolling digest and follow-up flag. `build(facts)` maps domain fields without
  reading `Context`; `consume=OnCreate(...)`/`ensure=True` make it one idempotent
  artifact per turn; `artifact_type=` selects a custom target. Downstream steps
  consume the result instead of rebuilding the conversation.
- **MCP server bridge.** `create_mcp_server` now preserves tool argument
  signatures through `__signature__` instead of executing schema-derived Python
  source; invalid parameter names fail with a clear error, missing client
  `input_schema` becomes an empty object schema, and context resources are
  ordered newest-first as documented.
- **LLM agent containers.** `LLMAgent`/`HITLLMAgent` share a common constructor,
  accept explicit `steps=` without overwriting their internal tool loop, and no
  longer need dummy `Step(ToolAnswer/Observation/PendingQuestion)` entries:
  `ToolUse`/`ToolUseHITL` declare their real outputs. `StructuredGenerateAgent`
  now requires `schema`, uses a stable result id per trigger, and has clearer
  prompt/fallback errors.
- **`StatusMachine` ergonomics.** Class and `from_funcs` forms share one
  constructor with typed `next_status`/`on_transition` callbacks and optional
  `consumes=`. `StatusState.inputs` scopes through `owner_key` (so custom keys
  work), and the machine declares no creates because it updates its target.
- **Conversation helpers.** `Transcript.entries()` (and the `TranscriptEntry`
  pairing) is now public, `Conversation.add_effect(effects, ...)` supports
  appending from inside a `Step`, and `window=0` correctly means "empty" in
  `Transcript.messages`/`Conversation.transcript`. `TurnContextStep` bounds its
  history to the current trigger and preserves `turn`/`session_id`.
- **Prompt template composition.** `PromptTemplate.partial(**defaults)` returns
  a variant without mutating the original, `required_variables` reports what is
  still missing after defaults, and `.hash` now covers defaults as well as the
  template text. `MessagesPrompt` accepts reusable `PromptTemplate` rows and a
  shared `defaults=` fallback (row defaults win). `PromptSequence` joins
  several system/user sections into one text, and `PromptPair` renders a
  system/user pair to a `RenderedPrompt` whose `.as_kwargs()` carries the
  rendered texts and prompt hash into `structured_llm`/`llm_reply`.
- **Conversation memory helpers.** `llm_digest_summarizer` now accepts
  `user=`/`schema=`/`render=`/`fallback=`/`max_fallback_chars=`: it can build a
  structured digest (`AnswerBody`), reuse `Transcript.render`, skip the LLM when
  no provider is configured, and fall back to the truncated previous+history
  text on errors/blank output. `ChatMemory.from_transcript(...)` binds every
  message type in a `Transcript`, so a two-type conversation no longer needs a
  hand-maintained `message_type=`.
- **`ChatReply` and transcript projections.** `ChatReply(Answer, field=...,
  render=..., extra=..., empty=...)` is a declarative terminal reply for
  `Chat`/`ChatAssistant` (the default selects the latest artifact whose field
  matches the turn id). `MessageSpec` gained `artifact_meta` and `state_field`,
  and `Transcript.render`/`.state()` now cover ids/query ids/sources and the
  `content` key, so `reply` and `session_state` can share one metadata hook.
- **`Route` and `NativeToolUse`.** `Route(on=..., key=..., cases=...)` builds
  case-routed `StepGroup` copies (only the route's `on` trigger is narrowed;
  later events keep working) and marks them for exclusivity validation.
  `ToolUse(mode="json" | "native" | "auto")` and `NativeToolUse` use the native
  tool loop (`run_tool_loop`) with textual fallback and JSON fallback;
  `@tool(progress="…")` gives per-tool localized statuses. `validate_contracts`
  now warns about `ambiguous_producer` types, suppressed for distinct cases of
  one `Route`.
- **Group-level `fallback`.** `create_step_group(..., fallback=Step)` runs a
  fallback step after the group retries are exhausted, in a fresh effects
  slot; the failed attempt is discarded, and its `produces` are accepted by
  patch validation. `fallback_on`/`fallback_skip` keep authz, guardrail and
  conflict errors from being silently turned into answers.
- **`ScopedCleanup` recipe.** `reactifact.recipes.cleanup.ScopedCleanup(
  Answer, scratch_types=(...,), scope="query_id")` reacts to `OnCreate(Answer)`
  and drops every scratch artifact in that scope. It declares `produces=()` and
  the real `deletes=(...)`, replacing the hand-written
  `CleanupTurn(Step[Answer])` + `related_all` loop.
- **Side-effect-only steps.** `produces=()` is now valid (including
  `@step(produces=())`), and `deletes=(T, ...)` is the declarative delete
  contract. Contracts show no creates and the real deletes; the runtime does not
  gate deletes on the declaration.
- **Inline verification ergonomics.** `reactifact.verify.Verify` now declares
  its own `VerificationResult`/`VerificationFailed`/`PendingQuestion` outputs,
  accepts a model class (`Verify(Answer)`) to self-schedule, uses an injected
  `Human`, and emits stable-id return-style results so re-verifying the same
  answer/version does not duplicate results or approval questions. The
  containing group no longer needs dummy `Step(...)` entries.
- **`Access` collaborator.** `reactifact.authz.Access` wraps
  `RuntimeResources.authorize`/`require_authorized` as an injectable step
  collaborator: `access.can(action, resource)` for a branch and
  `access.require(action, resource)` to raise. Steps no longer need the whole
  `RuntimeResources` just to check a permission; authz remains default-allow
  when no authorizer is configured.
- **`CurrentRequest`.** A read-only `Mapping` collaborator for
  `Runtime.arun(request=...)`, injected as `request: CurrentRequest` and
  mirrored by `Step.request`/`StepCall.request`; the `current_request()`
  function stays.
- **`Step.progress`.** Class steps and custom `ToolUse` subclasses can publish
  UI events with `self.progress(...)` without carrying `Context`; `ToolUse`/
  `ToolUseHITL.run` now type as returning `Any`, so an override may return
  `Emit`/`Ensure`/`Edit`/`Drop`/`Relate`.
- **`LLMSpec`.** `reactifact.providers.LLMSpec` names provider, model,
  credentials (`api_key`/`api_key_env`), proxy, auth knobs, retries and
  `allow_anonymous` in one value; `build(on_error=...)` returns a provider or
  `None` with `missing_key`/`missing_base_url`/`unknown_provider`/`build_error`.
  `openrouter` keeps fast mode, `anthropic` uses the Messages API with native
  `x-api-key`/raw-key defaults, `openai-compatible`/`local`/`ollama`/`vllm`
  cover anonymous local endpoints, and `api_key` is excluded from `repr`.
- **`[tool.reactifact]` config.** `validate`, `graph --check` and `check` read
  `groups`, `seeds`, `terminal`, `budget`, `scenarios`, `evals`, `overall` and
  `gates` from `pyproject.toml` when the matching flags are absent; flags still
  win.
- **`reactifact doctor` target modes.** It now accepts a `Chat`, `Pipeline` or
  `RuntimeResources` object (and a FastAPI `create_app` with all-default args),
  checks budget/memory there, and scans removed `Produce` usage via AST instead
  of a substring.
- **Skills.** `skills install --target opencode|all|auto` covers
  `.opencode/skills` and existing project layouts; the bundled skills now teach
  `scope=`/`Unscoped`, lifecycle consumes, side-effect-only steps,
  `TurnContext` and the low-level-API boundary, and a test rejects removed API
  names in skill text.

### Changed

- **Canonical import paths.** `ChatReply` now lives in
  `reactifact.chat.ChatReply`; the top-level `reactifact` namespace stays a
  curated shortcut. `reactifact.step`, `reactifact.consume`, `reactifact.chat`
  and `reactifact.tools.use` `__all__` are pinned by the freeze test, and the
  API reference has an import map (execution helpers such as `invoke_step` are
  no longer advertised in `reactifact.step.__all__`).

### Fixed

- **`MissingInputError` hint.** It no longer suggests `Consume(..., wakes=False)`
  for a typed parameter that implicit read-only inputs already cover; it points
  at the producer/seed or an explicit `Consume(T)` instead.
- **Annotated resolution.** Typed inputs now resolve with `include_extras=True`,
  so `Unscoped()` and other `Annotated` metadata survive into argument
  resolution.
- **Doctor false positives.** `Produces` in a docstring no longer counts as a
  removed `Produce`; `build_assistant`/`build_resources`-shaped objects are
  inspected when they are reachable, and a non-inspectable target says so.
- **Memory recipe contracts and bounds.** `WindowPruner` now declares
  `produces=()` and the real `deletes=(...)` instead of claiming to create the
  message type; `RollingDigestSummarizer` declares its message deletes too.
  `WindowSummarizer` handles batched messages and no longer recommends pairing
  with `WindowPruner` (pruning stalls its count-based cadence); for a bounded
  raw window use `RollingDigestSummarizer`. Invalid `window`/`every`/`keep`/
  `trigger` values are rejected, and `trigger < window` no longer produces a
  negative slice.
- **Prompt templating edge cases.** Unknown `!conversions` and nested format
  specs are rejected at construction, malformed braces get a template-context
  error, missing model attributes name the offending field, and
  `MessagesPrompt.hash` is no longer ambiguous when a template contains a
  newline. The docs now show the doubled-brace form for a placeholder inside a
  literal JSON object.

## [0.24.0] — 2026-11-27

### Breaking

- **The 0.x `agents` surface is gone.** `Agent`, `create_agent`,
  `validate_agents`, the `reactifact.agents` module and the `agents=` keyword on
  `Runtime`/`ChatAssistant`/`run_subflow`/`swarm`/`chat_agent` are removed.
  Use `StepGroup`, `create_step_group`, `validate_contracts(groups=...)`,
  `groups=` and `reactifact.step`; `Runtime.agents` is now `Runtime.groups`.
  The canonical names have been available since 0.21, so 0.24 completes the
  compatibility window.
- **LLM helpers take an `LLMProvider`, not a `Context`.**
  `structured_llm`, `json_schema_llm`, `llm_reply`, `chat_complete`,
  `chat_complete_full` and `StructuredLLM.call` now accept `LLMProvider | None`
  as their first argument. Use `llm.structured(...)` / `llm.reply(...)` when a
  provider is injected, or pass `context.resources.llm` explicitly. The
  `Context` union shim (and its `context=` keyword) is gone.
- **`consume()` removed.** Use `Consume(...)` or `OnCreate`/`OnUpdate`/
  `OnDelete`/`OnStale` directly; the factory duplicated the constructor. It
  had no separate deprecation release — 0.24 is the deliberate exception to
  the one-minor window, like 0.23's `Effects.ask/resume/act`.
- **`Artifact[T] | None` now resolves to a handle.** It previously fell into
  the data path and returned the model. Use `T | None` for optional data and
  `Artifact[T]` (or `list[Artifact[T]]`) for handles.
- **Optional provider parameters resolve from resources.** A parameter typed
  `LLMProvider | None` (and other optional services) now receives the
  registered provider instead of silently staying `None`; check
  `resources.has(...)` or make the parameter required if `None` was your
  fallback signal.
- **Pending HITL replies are `waiting: true`.** `Chat` now returns a structured
  `question` payload instead of an ordinary reply while a `PendingQuestion`
  exists; branch on `waiting` instead of assuming every reply has `reply`.
- **Knowledge point IDs include `chunk_index`.** Existing knowledge indexes
  need one full (non-incremental) reindex after upgrading; identical section
  bodies no longer collapse into one point.
- **`DocStore` is a protocol.** Instantiate `JsonDocStore` (default) or
  `SqliteDocStore`; `state_path=` keeps using JSON.
- **`MemoryIndex.count` is async.** Use `await index.count()`, matching the
  other backends and the `CountableIndex` protocol.
- **Hybrid retrieval fails loudly.** `min_score` with `hybrid=True` and
  `hybrid=True` on a dense-only index now raise `ConfigError` instead of
  silently degrading.

### Added

- **`Progress` collaborator.** Inject `progress: Progress` into a step to
  publish UI progress without the whole `Context`:
  `progress("Считаю смету…", count=3)` is a thin view over
  `Context.announce` (same `ProgressEvent`s, same `kind`s, never committed).
  `StepCall.progress` mirrors it for the legacy single-`call` form. Steps that
  only announce and then work with an LLM, tools or domain logic no longer need
  `Context`; `Context.announce` remains for code that already holds one.
- **Owned resources.** `RuntimeResources.register(..., owned=True)` hands a
  typed resource to the container: `await resources.aclose()` closes owned
  resources in reverse registration order (before `llm`/`embedder`) via an
  async `aclose()` or a sync `close()`, collecting failures into an
  `ExceptionGroup`. This makes per-turn `resources=` factories leak-free without
  a lifespan: `ChatAssistant` closes the fresh instance after every turn. The
  repair example marks `ImageRenderSettings` owned, so its image provider is
  closed with the resources instead of lingering until GC.
- **Pydantic resources.** An explicitly registered pydantic model is injected
  as a typed resource (`resources.register(Settings, ...)`), including
  `Settings | None`; unregistered models keep resolving as artifacts. Explicit
  registration wins over artifact resolution for that type. The repair
  example's `ImageRenderSettings` is now a pydantic model (validated/coerced
  config, frozen, `extra="forbid"`).
- **Implicit read-only inputs.** When a step declares `consumes` explicitly, it
  is the wake set: typed artifact parameters (`T`, `Artifact[T]`, lists of
  either) missing from it are added as `Consume(T, wakes=False)` automatically,
  preserving `When` conditions. Reads no longer need `wakes=False` boilerplate;
  contract validation, provenance and the context builder still see them as
  inputs. When `consumes` is derived from the signature, triggers and inputs
  still come from the signature, and `Wakes(False)`/`Latest` remain available.
  `Artifact[T]` parameters now derive their consume type in both modes.
- **Lifecycle consume subclasses.** `OnCreate`, `OnUpdate`, `OnDelete` and
  `OnStale` narrow `Consume` to one event type and inherit `condition=`,
  `wakes=`, `debounce=` and `include_subclasses=`. `OnDelete` takes
  `event`/`Trigger` because the artifact data is already gone.
- **`Ensure` return primitive.** `return Ensure(Model(...), id=...)` mirrors
  `Effects.create_once`; `source=` + `prefix=` mirror `create_once_from`. It is
  a no-op (including links) when the artifact already exists. `Emit` with an
  existing id stays the create-or-refresh (`upsert`) form.
- **Recipe cleanups.** `search_sources` / `source_ref_id` are the pure search
  helpers (`fan_out_sources` remains the effect-slot wrapper and accepts an
  explicit `effects=`); `materialize_doc` accepts `effects=` too;
  `correlation_id_of` centralizes the loop-key lookup. Recipes now use the
  return-style `Emit`/`Ensure`/`Edit`/`Drop`/`Relate` internally. The approval
  recipe is a package (`recipes.approval`) with unchanged public imports.
- **`IdempotentConsume`.** `IdempotentConsume(T, id_of=lambda a: ...)` wakes a
  step on `T` only while the derived target id is absent — the declarative form
  of `if context.get(derived_id): return None`. `collect()` excludes already
  satisfied triggers, and `wakes=False`/`debounce`/`condition` work as on
  `Consume`. The approval, router, reflection and plan-finisher recipes use it
  to drop hand-written guards.
- **Knowledge correctness.** Retrieval is scoped to the pipeline's `source_id`
  (shared indexes no longer mix corpora); `content_hash` covers content type and
  metadata, so ACL/title/tag-only changes re-index; `min_score` with
  `hybrid=True` and hybrid on a dense-only index now raise `ConfigError`;
  `KnowledgePipeline.aclose()` also closes the connector; `IngestStep` returns
  an `IngestReportArtifact` instead of writing through `Effects`.
- **Knowledge resilience.** `KnowledgePipeline.run(on_error="collect")` isolates
  per-document extract/chunk failures, keeps the previous index version and
  retries the document on the next incremental run; `IngestReport` now exposes
  `documents_failed` / `failures`. `on_progress` emits `IngestProgress` stage
  events, and `document_concurrency` parallelizes extraction with progress
  reported per document. Concurrent runs are serialized per
  `(state_path, source_id)` inside the process.
- **Knowledge connectors and extractors.** Connectors are now a package;
  `HttpConnector` handles explicit URLs or a sitemap with `ETag`/`Last-Modified`
  listing, and `S3Connector` (`knowledge-s3`) lists one bucket by `ETag`. `CsvExtractor`/`JsonExtractor` are dependency-free, and optional
  `PdfExtractor` (`knowledge-pdf`) / `DocxExtractor` (`knowledge-office`) cover
  PDF and DOCX. `run(batch_size=...)` bounds ingestion memory, and
  `IndexSource(principals=..., require_principals=True)` makes ACL filtering
  explicit. `cases_from_dataset` feeds retrieval metrics from eval datasets.
- **Knowledge scale and guardrails.** `DocStore` is now a protocol with
  `JsonDocStore` (default) and `SqliteDocStore` (transactional per-row state and
  run ledger); the knowledge demo uses the SQLite store. Built-in indexes
  validate vector dimensionality and raise `ConfigError` on a mismatch;
  optional index capabilities (`keyword_search`, `upsert_batch`, `count`) are
  runtime-checkable protocols instead of `getattr` probes, and pipeline
  signatures ignore private index caches.
- **Knowledge retrieval depth.** Hits now expose `dense_rank`, `keyword_rank`,
  `rerank_rank`, `score_kind` and a stable `chunk_id`; point IDs include
  `chunk_index` so duplicate bodies no longer collapse, and `SourceRef` gained
  a `fragment` for distinct chunk refs. `MMR(lambda_=...)` adds diversity
  before rerank, `IndexSource(expand="section"|"document")` resolves parent
  text through the connector, and `reactifact.eval` gained recall/precision/
  MRR/nDCG retrieval metrics with a knowledge adapter.
- **Knowledge retrieval.** `max_per_document` caps chunks per document before
  rerank; `query_by_vector` (module-level and on the pipeline) reuses a
  precomputed vector, with `query_text` required for hybrid/rerank. Built-in
  chunkers now add `section_index`/`chunk_index` citation coordinates.
- **`reactifact dev`.** Starts an ASGI app with reload, infers factory vs app
  from the target, and prints the app, `/contracts` and `/traces` URLs. A
  missing `.env` gets a hint instead of a bare uvicorn traceback.
- **`reactifact check`.** One gate for the quality loop: static contracts, any
  number of `@scenario` modules, and a `Dataset` eval against a `Pipeline`
  (`--gate KEY=VALUE`, `--overall`). Each stage reuses the dedicated CLI runner
  and the command exits non-zero when any stage fails.
- **`reactifact new agent`.** A one-file minimal Pipeline template (no web, no
  API key) with `reactifact run` / `trace` instructions.
- **CLI traces by default.** `reactifact run` writes `.reactifact/traces.db`
  (`--no-trace` skips it) and prints the run id; `reactifact trace` defaults to
  the same file, so the loop is `run` → `trace` with no path juggling.
- **`Daemon`.** A transport-neutral interval loop for a `Pipeline`
  (`seed_source(tick)`, graceful SIGINT/SIGTERM, `run_once`/`max_ticks`,
  per-tick error isolation) or a custom `tick=` function. `reactifact daemon`
  exposes it from the CLI, and the bundled daemon template now uses it instead
  of its own signal/loop code.
- **`Pipeline.as_tool()`.** Exposes a typed pipeline as a `Tool`: the MCP/LLM
  argument schema comes from `seed_type` and the result is the latest
  `answer_type`, so `create_mcp_server([pipeline.as_tool()])` needs no extra
  MCP adapter.
- **HTTP error envelope and request ids.** `create_http_app`/`create_chat_app`
  install `X-Request-ID` middleware and domain errors return
  `{"error": {"code", "message", "request_id", "trace_id"}}` (with the legacy
  `detail` alias); pipeline `/run` adds `X-Reactifact-Run-Id` and the
  no-answer failure uses the same envelope.
- **`reactifact demo --web`.** Serves the no-key demo in a browser: the answer,
  computed figures, citations, provenance graph, contracts page, trace
  dashboard and `/api/demo` JSON; the demo runs once into an in-memory trace
  store.
- **HITL in `Chat`.** A pending `PendingQuestion` now makes the default reply
  `waiting: true` with a structured question payload, `Chat.history` shows it
  across reloads, and `Chat(resume_pending=True)` turns the next user message
  into its answer — no separate HITL router or endpoint.
- **Provider-level LLM helpers.** `LLMProvider` now has default
  `structured`/`structured_json`/`reply`/`chat` methods (they delegate to the
  shared parse/retry policy and call `self.complete`, so traces/budgets still
  apply); `structured_llm`/`json_schema_llm`/`llm_reply`/`chat_complete` accept
  either a `Context` or an `LLMProvider`. `EmbeddingProvider.embed_one` is the
  single-text convenience.
- **`recipes.approval`.** `ApprovalIntent` / `ApprovalDecision` /
  `classify_approval` / `InterpretApproval` / `ClarifyApproval`: typed yes/no
  and deterministic text first, structured LLM only for unclear answers,
  `conditional`/`ambiguous`/low-confidence never auto-approve, and one typed
  follow-up instead of an approval loop. `ApprovalPolicy` bundles custom
  system/instructions/few-shot examples, domain phrases and the threshold, and
  stamps `policy_hash` on the decision. `ApprovalFlow` packs the two internal
  steps into a spreadable list, so apps only add their ask/action steps.
- **`Pipeline.validate()` / `.describe()`.** Static contracts plus seed/answer
  JSON Schemas on the pipeline itself — the transport-neutral "OpenAPI" the
  CLI and adapters share.
- **HTTP adapter for `Pipeline`.** `pipeline.router()` serves typed `/run` and
  streaming `/stream` routes (FastAPI derives validation and OpenAPI from
  `seed_type`/`answer_type`); `pipeline.http()` returns a ready app with
  `/docs`, `/contracts`, `/traces` and fail-fast contract validation.
  `PipelineRoutes` overrides the paths or omits a route.
- **Sessionful chat app.** `chat.http()` mounts a ready FastAPI app over a
  `Chat` with `/docs`, `/contracts` and `/traces`; `ChatRoutes` adds the
  non-streaming `POST /chat`, `/chat/history`, `/chat/clear` (GET/POST method)
  and keeps sessions/history in the `Chat` store. `Chat.validate()` and
  `.describe()` mirror the Pipeline surface.

### Fixed

- **Tool runs and HITL edge cases.** `ToolOutput(error_info=...)`-only results
  count as failures, dict `tool_calls` arguments and malformed native payloads
  are handled, sync `DeferredToolGroup` loaders work, unknown message roles map
  to `user`, and approval questions no longer consume `max_asks`.
- **Typed input resolution.** Parameters named `context`/`progress`/`event` no
  longer shadow collaborators; `trigger`/`inputs` stay reserved; `Annotated`
  is normalized before shape checks and `Latest` handles every union member.
- **Verification.** `Verify` validates threshold/on_fail/required metrics,
  copies metrics, records skipped metrics and `answer_version`, links results
  to the answer with a `verifies` edge, and uses an English configurable
  question.

## [0.23.0] — 2026-11-25

### Added

- **`Chat` facade.** `Chat(steps=..., seed_type=..., answer_type=...)` derives
  the user-message and reply hooks from types, accepts a `seed_factory` (request
  metadata) and a `per_turn` async context manager; `invoke/stream/history`
  delegate to `ChatAssistant`; `chat.router()` returns the FastAPI router and
  `chat.test_client()` an isolated in-memory copy (`TestChat`). `Chat` also
  takes `traces=`/`trace_sample=`/`lifespan=` (parity with `Pipeline`),
  `await chat.answer(...)` returns the typed `answer_type`, and
  `TestChat.override(Type, instance)` replaces a typed resource.
- **`Pipeline.answer()` parity.** `Pipeline.answer(seed)` / `aanswer(seed)`
  return the typed `answer_type`; `TestPipeline` delegates them and honours
  `trace_sample=`.
- **Tool DI and policies.** A `@tool` parameter annotated with a plain class is
  resolved from `RuntimeResources` (and omitted from the JSON schema);
  `@tool(retry=RetryPolicy(...), timeout=...)` retries transient failures
  (retryable `ToolError`s too); a pydantic return type fills `ToolOutput.data`
  (a `list[Model]` becomes `{"items": [...]}`);
  `execute_tool(..., resources=...)` supplies collaborators outside a step.
  `Annotated[T, Inject()]` marks an otherwise ambiguous collaborator
  explicitly (`Depends` is a FastAPI-style alias); `ToolUse` now returns a
  structured tool error (code/retryable) to the model. `from __future__ import annotations` signatures resolve their
  types.
- **Function-first recipes.** `PlanExecute.from_funcs(...)` and
  `ReflectionLoop.from_funcs(...)` build the flow from plain (sync or async)
  hooks; `flow.group()` / `flow.pipeline(seed_type=...)` wire the consumes and
  return a ready `StepGroup`/`Pipeline`; both are now typed as
  `StepGroup`/`Pipeline`.
- **Static contracts (`reactifact contracts`).** `describe_contracts(groups)`
  renders the declared steps, consumes/produces, tools, timeout and retry as
  Markdown or JSON; no run and no LLM. CLI:
  `reactifact contracts <module> [--format md|json] [--out PATH]`. The
  optional `reactifact.contracts.web.create_contracts_router(groups)` serves the same page at
  `/contracts`, JSON at `/api/contracts`, Markdown at `/contracts.md`.
- **FastAPI error handlers.** `reactifact.web.install_error_handlers(app, *,
  extra=...)` maps authorization, guardrail, quota and merge errors to JSON
  HTTP responses (403/422/429/409).
- **Connected tool provenance.** `ToolUse`/`ToolUseHITL` link their observations
  and final answer `derived_from` the triggering artifact; devops report,
  reply and memory steps now emit their provenance edges too.
- **Trace writes keep their type.** `Link`/`Unlink` no longer shadow the
  `Create` entry in `write_refs`, so trace columns and graph labels keep the
  real artifact type.
- **Faster large traces.** The diagram request is lazy (visible graph only),
  sequence source is generated on demand, provenance node collection stops at
  the cap, and the router caches bounded diagram sources per immutable run.
  The FastAPI template gzips large JSON responses.
- **Leaner trace diagrams.** The evidence graph renders lazily when visible,
  caps nodes/edges (`max_mermaid_nodes`/`max_mermaid_edges`), shortens artifact
  ids, shows an empty state when no `patch.link` edges exist, makes nodes link
  to their artifact JSON, and no longer re-parses on a theme switch before the
  first render.
- **Product contracts page.** `/contracts` has a light/dark toggle, search,
  counts, a collapsible group → step → tool tree with anchors, copy-JSON /
  collapse-all, favicon, and a zoomable connection graph (fit, drag-to-pan,
  ctrl/⌘ + wheel, capped for large modules). The FastAPI template mounts it
  when `APP_CONTRACTS_ENABLED=true` (default).
- **Trace dashboard branding.** The `/traces`, `/sessions` and run pages share
  a favicon matching the sidebar mark (`/traces/assets/favicon.svg`).
- **Friendlier `StatusMachine`.** The generic `StatusMachine[Model]` now
  supplies `artifact_type`; transitions pick the latest target by `updated_at`;
  `StatusState[StatusT]` exposes a typed `status`; `StatusMachine.from_funcs(...)`
  builds a machine from a pure `next_status` callback.
- **Friendlier `materialize_doc`.** It accepts an `Artifact[SourceRef]`, a plain
  `SourceRef`, or a `Handle`; `doc_type=` builds the document without a custom
  factory; `refresh=False` reuses an existing `resolved:{ref_id}` (the default
  re-fetches, preserving the old behaviour); `on_error(ref, exc)` reports a missing source
  or resolve failure. `fan_out_sources(..., as_artifacts=True)` returns the
  handles for the same-step path.
- **Portable trace reports and diff.** `RunTrace.to_text/to_markdown/to_html`,
  `reactifact trace --format md|html|json|text --out`, and
  `reactifact trace <run> --against <other>`; `Pipeline(traces=True|path)`
  records every run and fills `RunResult.trace_id` / `.trace()` without
  FastAPI.
- **Tail trace sampling.** `Tracer(sample=...)` / `SamplingPolicy(rate=,
  always_on_error=, always_if=)` keeps every failed run, a configurable
  predicate set, and a deterministic slice of successes.
- **Trace retention policy.** `RetentionPolicy(max_runs=, max_age_days=,
  keep_failed=, keep_tags=)` on `TraceStore`/`PostgresStore`, plus
  `reactifact traces prune <db> [--keep] [--days] [--keep-failed]
  [--keep-tag] [--dry-run]`.
- **Typed resource injection and `Pipeline.override`.** Step parameters
  annotated with a registered type (or a built-in resource like
  `LLMProvider`/`EmbeddingProvider`) are injected from `RuntimeResources`;
  `pipeline.override(Type, instance)` swaps them for tests without rebuilding
  resources. `Pipeline(llm=...)` is the one-provider shortcut; multiple
  providers belong behind a router/fallback object, not a second DI slot.
- **`Pipeline` lifespan and `test_client()`.** `lifespan=` + `async with` open
  and close long-lived resources (clients, indexes) once; `pipeline.test_client()`
  returns a copy with isolated overrides and an in-memory trace store for tests.
- **`Human` / `Outbox` collaborators.** HITL (`ask`/`resume`) and outbound
  intents (`act`) move off `Effects` into injected collaborators
  (`human: Human`, `outbox: Outbox`, or `call.human` / `call.outbox`).
  `Effects.ask/resume/act` are removed, so `Effects` is again a pure
  data-write surface.
- **`Edit` / `Drop` / `Relate` return instructions.** Simple mutations no longer
  need an `Effects` parameter: `return Edit(ticket, status="closed")`,
  `Drop(artifact)`, `Relate(answer, "supported_by", evidence)` compile into the
  same atomic patch. `Emit` stays the create-with-id/links form.
- **Provenance vocabulary.** `reactifact.provenance` exports `RelationName`
  (`SUPPORTED_BY`, `DERIVED_FROM`, `CALCULATED_FROM`, …) and the same names
  at top level. `@step(provenance=...)` replaces the never-released stringly
  `auto_link=` name; a step whose `produces` is inferred from its return
  annotation links its resolved inputs with `DERIVED_FROM` by default.

- **First-class branch/parent tracing.** `RunTrace.parent_run_id` and
  `RunTrace.branch` are populated from `trace_metadata` (subflows and branch
  runs), stored in SQLite/Postgres with migrations, and returned by
  `query()`/`get()`. `TraceStore.query(branch=..., parent_run_id=...)` filters
  runs, and `TraceStore.children(run_id)` returns a run's children oldest-first,
  so a dashboard can render the tree without scanning every trace in memory.
  `create_trace_router` exposes `/api/traces/{id}/children` and passes the new
  filters through; the run page has a **Branches** card (parent link + child
  runs) that uses them.

- **`reactifact demo`.** A self-contained, no-API-key pipeline that makes the
  framework's claim observable in one command: four pydantic models, three
  `@step` functions that never import each other, a figure computed in plain
  Python, an answer linked to its evidence (`supported_by` /
  `calculated_from`), and a second run that prints the same `context_hash`.
  Runs in ~3 seconds; `--plain` disables ANSI colour. The source is
  `reactifact/demo.py`, so the demo doubles as the smallest copyable example.
- **Provenance as a query.** `context.why(artifact)` walks outgoing provenance
  edges breadth-first (`relations=` to filter, `max_depth=` to stop) and
  `context.sources(artifact)` returns the deduplicated source locators behind
  an artifact — the hand-written BFS in the demo is gone. `@step(provenance=...)`
  links each created artifact to the inputs the step actually resolved; an
  explicit `link` for the same pair wins, so deliberate provenance is never
  overridden.
- **`StepGroup` is the public name; `Agent` is a deprecated alias.** Steps stay
  the model; a `StepGroup` is the optional unit that shares a trigger, retry
  policy, timeout, priority, concurrency limit or commit. `create_step_group`
  builds one and `Runtime(..., groups=[...])` is the new keyword;
  `Agent`, `create_agent` and `agents=` keep working as 0.x aliases. Tracing
  still records the group name on the span (`AgentSpan.agent`, unchanged for
  telemetry compatibility; `StepGroupSpan` is the new alias and `.group` reads
  the same value) plus the step name in `StepRun.name`. The class now lives in
  `reactifact.step`; `reactifact.agents` is a deprecated re-export module.
- **`Runtime(steps=[...])`.** Raw steps are wrapped in an implicit group of one,
  so the common pipeline needs no `create_step_group` call at all. `steps=` and
  `groups=` can be passed together (steps first, then groups); wrong types fail
  at construction with a message pointing at the right keyword, and `agents=`
  cannot be combined with either new keyword.
- **Step-level scheduling knobs and `name=`.** `Step` now carries `priority` and
  `concurrency_limit` (copied into the implicit group created by
  `Runtime(steps=...)`), and `@step(..., name=...)` sets the trace/error label
  without adding a grouping concept. Grouping stays in `StepGroup` only.
- **`validate_contracts(steps=..., groups=...)`.** Validation mirrors the
  runtime: raw steps, explicit groups, or both (steps first). `validate_agents`
  remains as the deprecated alias; `ValidationIssue.groups` replaces `agents`
  with an `.agents` compatibility property.
- **`Emit(model, id=..., links=...)` for return-style steps.** Sets an explicit
  artifact id and provenance in the same expression, so the simple return form
  no longer forces a drop to `effects.create`/`link` just to pin an id.
- **`Pipeline.run(seed)` / `arun` / `astream`.** A reusable facade over
  `Context` + `Runtime`; each run seeds one artifact and returns a `RunResult`
  with `.latest(Type)`, `.sources(artifact)` and `.hash` — the three-line
  on-ramp instead of `context.create` + `run` + `latest`. `seed_type=` /
  `answer_type=` name the request/response models, and `reactifact run
  module:pipeline "text"` runs one from the CLI.
- **`reactifact validate <module>`.** Static contract checking is now a CLI
  command, not only `graph --check`; same `--seed`/`--terminal` flags.
- **Friendlier missing-input errors.** A typed parameter with no matching
  artifact now names the step, the available types, the groups that produce the
  missing type, and suggests `Consume(..., wakes=False)` when the step woke too
  early.
- **`Step.retry` and `steps=` for chat.** `retry=` is copied into the implicit
  group like `priority`/`concurrency_limit`; `ChatAssistant`/`chat_agent`
  accept raw `steps=` and wrap them.

### Breaking

0.23 lands the removals scheduled in 0.20; the remaining bridges stay until
0.24. The [0.23 migration guide](docs/en/migration-0.23.md) has the
replacements.

- **The `reactifact.produce` compatibility shim.** `Produce`, `ProduceCall`
  and `@produce` are gone (they were scheduled for removal in 0.23); use
  `Step`, `StepCall` and `@step`.
- **`also_creates=` / `reacts_to=` on steps.** Declare every output in
  `produces=(Primary, Extra)` and every input/trigger in `consumes=(...)`
  (or `Consume(..., wakes=False)`); the runtime no longer reads the old
  class attributes or constructor keywords.
- **`Effects.ask` / `Effects.resume` / `Effects.act`.** HITL and outbound
  intents moved to the injected `Human`/`Outbox` collaborators; `Effects` is
  now only `create/update/delete/link/upsert/unlink`. Unlike the removals
  above, this one has no separate deprecation release: `Human`/`Outbox` land
  in 0.23, so it is a deliberate exception to the one-minor window.

## [0.22.0] — 2026-11-21

### Added

- **`reactifact new app|daemon` and `reactifact doctor`.** The CLI can scaffold
  the bundled FastAPI chat template (auth, scoped sessions, SSE, traces,
  settings-driven budgets/LLM) or the scheduled-daemon template (LLM/budget,
  traces, graceful shutdown, one-shot smoke mode), offline; `doctor` diagnoses a
  settings/app factory (auth, stores, provider/model, budgets, session scoping,
  deprecated aliases). The templates ship as `reactifact.templates` package data;
  the FastAPI one depends on `reactifact[web]`, so FastAPI remains optional for
  the core package. CI generates both templates from the built wheel and runs
  their tests, ruff/mypy and a `doctor` smoke before publishing.
- **`code_review` example.** A unified diff becomes changed files, per-file
  findings (deterministic rules plus optional LLM) and a Markdown report linked
  to each reviewed file; runs offline via `python -m examples.code_review.main
  --demo`.
- **`MemoryStore` provenance and session erasure.** `MemoryRecord` gained
  `kind` / `source_session` / `source_artifact` / `source_version`;
  `remember_from(artifact, key=..., source_session=...)` indexes a curated
  artifact (its summary + a pointer back at the version) and
  `forget_source(session_id)` erases everything derived from one session. The
  session is an explicit argument (from the request/user artifact/app state),
  not ambient runtime state; `forget_source("")` is rejected. The report stays
  the source of truth — the store is a rebuildable cross-session index, not a
  copy of the chat history.
- **Per-request resources for chat turns.** A `resources=` factory on
  `ChatAssistant` may take `(session_id, request)`, so each turn can build
  tenant/user-scoped resources. The caller's `request=` mapping is passed
  through unchanged.
- **devops example: identities, authorization, per-user memory.** `admin1` /
  `admin2` run with a `Principal` + `PermissionPolicy` (the analyst cannot start
  the Ansible agent), each with its own `MemoryStore` namespace; report
  summaries are recalled into routing in later sessions and erased by
  `forget_source` (GDPR-style). The web UI gains an `X-User` demo-identity
  selector and per-user sessions.
- **`MemoryStore` recipe.** Namespaced long-term memory over any `KVBackend`:
  `put/get/list/search/delete/forget`, mandatory namespace (store-level or per
  call), tags, `ttl_seconds`, deterministic keyword search (stems/plurals) with
  an optional custom `searcher`; JSON records persist through file/SQLite/
  Postgres. Adds a `memory` tour scene.
- **Static contract validation (`validate_agents`).** Checks consumed types
  against producers/seeds (errors), dead outputs/never-scheduled/unreachable
  agents/cycles without a bounding Budget (warnings); `ValidationReport.render()`
  / `raise_for_errors()`. CLI: `reactifact graph <module> --check --seed TYPE
  --terminal TYPE`. Adds a `validate` tour scene.
- **`Experiment` / Arena.** Runs named variants over one `Dataset`, each example
  on its own `base.branch()`; scores with the existing `reactifact.eval`
  evaluators and returns `ExperimentReport` (`VariantResult` with report,
  cost/tokens/latency and contexts). Winner is highest quality (a chosen
  `metric=`, or weighted overall) with cost/latency as tie-breakers; `render()`
  prints a Markdown table. Adds an `experiment` tour scene.
- **Tool record/replay + `Runtime.replay_run`.** `RecordingToolRecorder` /
  `ReplayToolRecorder` capture tool calls (tool + exact args → output or
  exception) in JSONL; a replay with no matching call raises `ReplayMiss`.
  `Tool.execute` is now the single instrumentation point: direct calls inside a
  step get the same `ToolRun`/trace hooks as `execute_tool`, and are recorded/
  replayed too. `Runtime.replay_run(llm_recording=, tool_recording=, model=,
  save=False)` temporarily installs the replay wrappers, runs a normal turn and
  restores the resources, so a run reproduces without network/tool I/O.
- **`swarm` recipe.** Peer-to-peer agent handoffs via a `Handoff` artifact:
  each hop runs the target through `run_subflow`, records a provenance-linked
  `Handoff` in the returned Context, and stops at the first non-handoff output
  (linked `derived_from`). `max_hops` and `allow_repeat=False`
  (`SwarmCycle`/`SwarmLimit`) prevent runaway chains. Adds a `swarm` tour
  scene.
- **`map_reduce` recipe.** Fans out stable `MapTask`s (`map-task:{key}:{i}`),
  one `MapResult` per item, then a debounced `ReduceStep` that runs once all
  results for the key exist (`map-reduced:{key}`). `on_error="collect"` keeps a
  failed item as `MapResult(error=...)` and reduces the rest; `"fail_fast"`
  propagates. The child run has its own commit DAG, reuses the parent
  tracer/budget and links `trace_metadata.parent_run_id`. Adds a `map_reduce`
  tour scene.
- **Subflows (`run_subflow`).** Runs one or more child agents on an isolated
  `Context` (or a `parent.branch()` with `isolate=False`), returns
  `SubflowResult` (`context`, `seed`, `outputs`, `output`, `run_id`,
  `parent_run_id`, `stats`), optionally links outputs to the seed for
  provenance, passes the parent's tracer, and stamps the child trace's
  `trace_metadata.parent_run_id`. The shared resources mean the parent's
  `BudgetLLM`/tracker already counts child usage. `Context.touch(id)` wakes
  child agents from an existing branch artifact; the tour gained a `subflow`
  scene.
- **Optimistic concurrency and merge policies.** `effects.update(...,
  expected_version=...)` (also `Patch.update`/`Context.update`) records the
  version the writer read; the runtime validates every `expected_version` in a
  generation before applying any patch and raises `ArtifactConflict`, so a
  conflict leaves no partial commit. `Context.merge(other, policies={Type: fn})`
  can resolve a diverged artifact deterministically; without a policy it stays
  fail-loud with `MergeConflict`. `ArtifactConflict`/`MergePolicy` are exported;
  the tour gained a `conflicts` scene.
- **Tour scenes for the new runtime features.** `examples/tour` gained five
  offline scenes: `resilience` (`Agent.retry`/`RetryPolicy` + `Step.timeout`),
  `hitl` (schema-backed question + typed `context.resume`), `time_travel`
  (`context.checkpoints()`/`at()` + `SessionStore.fork`), `events`
  (`Runtime.astream_events` across all stream modes), and `conflicts`
  (`expected_version` + merge policy), each covered by `tests/test_tour.py` and
  documented in the tour README.
- **Typed run events (`Runtime.astream_events`).** A `RunEvent` union with
  `RunStart`/`GenerationStart`/`AgentStart`/`AgentRetry`/`AgentEnd`/`ToolStart`/
  `ToolEnd`/`ArtifactWrite`/`Values`/`LLMDelta`/`CustomEvent`/`RunEnd`/
  `RunFailed`, selected by `stream_mode`: `custom`, `updates`, `values`,
  `debug`, `messages`. `RunStart`/`RunEnd`/`RunFailed` always fire; a failed run
  yields `RunFailed` and re-raises. The legacy `astream()` still yields
  `ProgressEvent`s. `Tracer.on_llm_delta`/`wants_llm_deltas` add opt-in token
  deltas (a normal `TraceStore` pays nothing per token).
- **Checkpoints and session forks.** `ContextCheckpoint` is a lightweight view
  of one commit; `context.checkpoints()` / `context.checkpoint(id_or_version)`
  list/resolve history, `context.at(...)` accepts a commit id or checkpoint
  (not just a version), and `SessionStore.fork(..., new_id=..., at=...)` (also
  `Session.fork`) starts an independent session from a past state. `replay`
  gained `--at <commit-id>` and `replay_context(at=...)`; `store.checkpoints(id)`
  lists history without opening a session.
- **Typed HITL answers.** `PendingQuestion` gained `resolution_schema` and
  `resolution_data`; `effects.ask(..., schema=Model)` stores the model's JSON
  Schema, and `effects.resume(question, answer)` / `Context.resume` accept a
  Pydantic model or mapping. The legacy `resolution: str` is preserved (typed
  data is mirrored as JSON), and `approved()` / `answer_text()` read either
  form. `ToolUseHITL`, the supervisor recipe and A2A use the helpers, so typed
  approvals/answers work without string parsing.
- **Per-agent execution policy: retries and timeouts.** `Agent` (and
  `create_agent`) accepts `retry=RetryPolicy(max_attempts=…, backoff=…,
  max_backoff=…, retry_on=…)` and `timeout=…` seconds. The runtime applies them
  per execution: a retry gets a fresh `Effects` slot (a failed attempt's effects
  are discarded, only the successful patch commits), `on_agent_retry` reports
  each failed attempt, and `CancelledError` is never retried. External side
  effects still belong in the outbox.
- **`Step.timeout` (and `@step(timeout=...)`).** A hard per-step deadline: the
  runtime cancels the step, the agent fails (its `Effects` slot is discarded, so
  no partial step commit), and `Agent.retry` may retry the whole agent. Use it
  for multi-step agents with different latency budgets; a one-step agent is
  already covered by `Agent.timeout`.
- **`Tracer.on_agent_retry`.** Lifecycle hook fired after a failed attempt that
  will be retried; `CompositeTracer` fans it out and isolates failures.
- **`Tracer` lifecycle hooks for live observability.** `on_agent_start`,
  `on_tool_start`, `on_tool_end` and `on_commit` run alongside the existing
  `on_turn_begin`/`on_span`/`on_turn_end`, so an app can build a live event log
  (agent/tool progress, committed artifacts) instead of waiting for the finished
  trace. Hooks are sync, best-effort and exception-isolated; `on_tool_start`
  receives args only when `RuntimeResources(record_tool_args=True)` (redacted).
- **`RunTrace.scope` and `RunTrace.metadata`.** `Runtime(trace_scope=...)` or
  `request={"workspace_id": ..., "trace_metadata": {...}}` stamp a run; both
  SQLite and Postgres stores persist them, and `query(scope=...)` /
  `sessions(scope=...)` (also `?scope=` on the dashboard API) filter by
  workspace.

### Changed

- **The FastAPI template ships only wired settings.** The unused RAG/embedding
  placeholders were removed; a RAG project will be a separate template instead
  of dead `APP_RAG_*` switches in the chat template.
- **Deprecated 0.1.x aliases leave the top-level public surface.** `Produce`,
  `ProduceCall` and `@produce` remain importable from `reactifact` and
  `reactifact.produce` for the 0.21 compatibility window, but are no longer in
  `reactifact.__all__`; they are removed in 0.23.0. New code uses
  `Step`/`@step`/`StepCall`.

### Fixed

- **Devops memory is indexed after the report commits.** `RememberReport` no
  longer writes `MemoryStore` inside a step; the recipe now provides
  `memory.remember_after_commit(...)` (a `PendingAction`) and
  `MemoryStore.dispatch` (the outbox handler), and the app wires
  `dispatcher=MemoryStore.dispatch`. A failed generation can no longer leave a
  memory entry pointing at a report version that was never committed.
- **`ChatAssistant.history()` no longer builds per-turn resources.** A
  callable `resources=` factory was invoked (and an LLM/HTTP client created)
  just to read a session; the read-only path now opens with the shared instance
  (or plain resources), so there is nothing to leak and no wrong user scope.
- **`reactifact graph` renders step-style agents completely.** `blueprint`
  used only `step.artifact_type` (the first produced type) and only an explicit
  `agent.consumes`, so agents whose steps declare multiple produces/consumes
  (e.g. the devops router) lost edges. It now unions every step's `produces`
  and `consume_specs()`; the devops README map is regenerated.
- **Agent/tool timeouts are no longer reported as `budget_time_exceeded`.**
  Only the turn's own `Budget.max_seconds` deadline sets
  `RunOutcome.BUDGET_TIME_EXCEEDED`; a `TimeoutError` raised by an agent's
  `timeout` (or a tool) now propagates as that agent's error, so retry policy
  and `isolate_errors` handle it normally.
- **Streaming LLM calls are now traced.** `RecordingLLM.stream` records one
  `LLMCall` per stream (concatenated response, terminal usage, errors, latency);
  previously streamed calls were invisible to traces/metrics/cost. The buffer is
  clipped to `trace_truncate` and the recording happens once at stream end, not
  per chunk.

## [0.21.0] — 2026-11-16

### Added

- **`reactifact.knowledge` — optional, code-first knowledge ingestion.** A
  linear `Connector -> RawDocument -> Document -> Chunk -> Index` pipeline with
  incremental `DocStore` state, metadata/ACL-aware reconciliation, hybrid
  retrieval (BM25 + Reciprocal Rank Fusion), and `MemoryIndex` / `SqliteIndex` /
  `QdrantIndex` backends. It reuses core `EmbeddingProvider`s instead of
  shipping a second settings/provider layer, and has no YAML/CLI/plugin
  registry. `IndexSource` and `IngestStep` are the explicit bridges into
  `reactifact.Source` / `reactifact.Step`. Ported from alvis; see
  [docs/en/knowledge.md](docs/en/knowledge.md) and
  `examples/knowledge_base/build.py`.
- **Domain rerank hook for knowledge queries.** `query(..., rerank=...)` (and
  `IndexSource(rerank=...)`) accepts a sync or async
  `(query, candidates, top_k) -> hits` callable. It runs after dense/hybrid
  retrieval and `min_score`, receives over-fetched candidates, and may reorder
  or filter them. Exceptions propagate so relevance bugs are not silently
  masked.
- **Built-in LLM reranker helper.** `llm_reranker(llm, ...)` returns a
  `RerankFn` built on the core chat `LLMProvider` (independent of the
  `EmbeddingProvider` used for the index). It supports `system_prompt`,
  append-only `instructions`, a custom `user_prompt`, excerpt truncation and an
  `on_error` callback; validates that the model returned a permutation and
  fails soft to the original order. The raw `rerank=` hook stays fail-loud.
  `RERANK_OUTPUT_CONTRACT`, `DEFAULT_RERANK_SYSTEM` and
  `render_rerank_prompt` are public.
- **Built-in `FilesystemConnector`.** The knowledge layer now ships a dependency-
  free local-docs connector with content fingerprints, `fetch(uris=...)` for
  incremental runs and a fail-fast missing-root check. `Source` remains the
  retrieval-time protocol; `Connector` is ingestion-time, and `IndexSource`
  bridges the two.
- **Optional knowledge status router.** `reactifact.knowledge.web.
  create_knowledge_router(docstore, index=...)` serves a read-only
  `/knowledge` page and `GET /api/knowledge/status` with per-source last-run
  counts, errors, embed-cache hits and recent run history. `DocStore.snapshot()`
  exposes the same ledger to application code. It is mounted separately from
  `reactifact.tracing.web` and requires the `web` extra.
- **Optional ChromaDB index.** `ChromaIndex` adds a `chromadb`-backed dense
  store (`reactifact[knowledge-chroma]`) with deterministic IDs, per-source
  reconcile, metadata filters and ACL visibility. It is imported lazily, accepts
  an injected `client=`, and degrades hybrid queries to dense-only because the
  adapter does not implement keyword search.
- **Optional pgvector index.** `PgVectorIndex` stores vectors in a Postgres
  `vector` column (`reactifact[pg]`), with deterministic IDs, per-source
  reconcile, server-side metadata/ACL filters and `tsvector` keyword search for
  hybrid retrieval. `dsn=`/`dsn_env=` and `text_search_config` are configurable.

## [0.20.2] — 2026-11-13

### Fixed

- **Textual tool-call parsing handles real DeepSeek DSML.** `parse_textual_tool_calls`
  now recognizes `<｜｜DSML｜｜invoke>` / `<｜｜DSML｜｜ parameter>` tags with ASCII
  or fullwidth pipes, an optional `DSML` token, surrounding whitespace, and
  single or double quotes. `looks_like_tool_markup` also flags truncated DSML
  remnants (closing tags with no opening `invoke`), so `run_tool_loop` falls back
  instead of surfacing raw markup as the answer.

## [0.20.1] — 2026-11-11

### Added

- **`on_result` progress hook for eval runs.** `aevaluate()`/`evaluate()` accept
  `on_result: Callable[[EvalResult], None]`, called once per example
  immediately after it is scored. Batch reports are unchanged; long suites can
  stream per-case progress instead of waiting for the final `EvalReport`.

## [0.20.0] — 2026-11-10

### Why 0.20.0

0.1.x accumulated duplicate declarations and hidden framework machinery: a
produce both declared `Agent.consumes` and `Produce.reacts_to`, trigger guards
repeated the type contract inside `produce()`, correlation was hand-rolled as
stable-id lookups, and application state mutated through `self.effects` while
`Artifact` kept a second history list. A production port showed the cost in app
code, not framework code.

0.20.0 makes the reaction contract explicit and typed: a `Step` owns its
`consumes`/`produces`, inputs arrive as typed parameters, effects are injected,
and artifact versions are content-addressed state rather than a mutable side
list. The commit DAG remains the provenance layer.

This is a new core release; `0.20.0` follows the `0.17.x` line. See the
[0.1.x → 0.20.0 migration guide](docs/en/migration-0.20.md).

### Breaking

- **`Step` is the canonical unit.** `Produce`/`ProduceCall`/`@produce` remain
  compatibility aliases; new code uses `Step`/`StepCall`/`@step`.
- **`Agent.steps` is canonical.** `Agent.produces` remains a compatibility
  property; declarative agents declare contracts on steps, not on the container.
- **`self.effects` is removed.** Class steps receive `effects: Effects` in
  `run()`; `@step` functions use `call.effects` (and may take typed inputs).
- **`Artifact` is a frozen handle.** `Artifact.update()`, `_history` and
  in-place mutation are gone; updates go through `Context`/effects. Historical
  reads move to `Context.artifact_version` / `version_history` /
  `find_versions`; `Artifact.at/history/diff` remain deprecated bridges.
- **Session payloads are v2.** Artifacts serialize as a version index plus
  `blobs` keyed by `(data_type, content_hash)`, and commit `Create`/`Update`
  operations use `data_ref`. v1 payloads still load through the registered
  migration.
- **`compact(keep_versions=…)` is authoritative.** Trimmed versions are not
  resurrected from the retained commit log.
- **`ProduceRun` is now `StepRun`.** `ProduceRun` remains an alias.
- **Removed the legacy example set** (`a2a`, `adaptive`,
  `incident_commander`, `ledger`, `llm_ladder`, `map_reduce`, `plan_execute`,
  `reflection`, `research`, `summarize`, `supervisor`, `support_copilot`,
  `time_travel`) together with their tests.
  The remaining reference applications are `devops`, `knowledge`, `forklab`,
  `repair`, `medic_lab`, `fintech_audit`, `starter_app`, `chat`, `outbox`,
  `repo_agent`; `tour` isolates the primitives.

### Added

- **Typed step inputs and annotations:** `Annotated[T, When(...)]`,
  `Annotated[T, Wakes(False)]`, `Latest[T]`, `list[T]`, `list[Artifact[T]]`,
  `Artifact[T]`, and typed `@step` function signatures.
- **`Scope(field, owner=Type, key=fn)`** for correlated typed inputs; owner
  artifacts match by id, other inputs by the scope field, and `key` handles
  keys stored in `notes`.
- **`StatusState`** for `StatusMachine.next_status(state)` over key-scoped
  inputs (`all`/`any`/`latest`).
- **Content-addressed `ArtifactStore`:** immutable `ArtifactVersion` records,
  `content_hash`, version/content indices, and `Context.find_versions`.
- **Architecture split:** `context/`, `runtime/`, `branching/`, `step/`,
  `tools/` packages, plus `runtime/outbox`, `runtime/patch`,
  `runtime/budget`, `runtime/loop`, `context/index`, `context/pending` and
  `context/serialization`.
- **Lazy providers:** only contracts and fakes load with `reactifact`;
  concrete vendors resolve on first access.
- **`import-linter` contracts in CI** for core/context/provider/recipe
  dependency direction.
- **`@step` functions** can now use the same typed parameter surface as class
  `run()`.
- **Trace timing:** `LLMCall.started_at` and `StepRun.started_at` are recorded
  alongside latency, so the dashboard timeline and OTLP/Langfuse waterfalls
  place parallel steps/calls accurately instead of guessing.
- **`examples/tour`**: four small offline scenes for versions/compaction,
  typed selectors, SQLite resume/replay and an optional `--llm` model step.
- **Restored `examples/outbox` and `examples/repo_agent`** on the 0.20 `Step`
  API: outbox covers one-delivery dispatch/replay/merge/retry; repo_agent gates
  a destructive `git_commit` behind `PendingQuestion` approval.

### Changed

- Trace sequence diagrams show `Runtime → agent` triggers, `agent → LLM/tool`
  calls and `agent → Runtime` commit summaries instead of only self-loops.
- Trace overview adds LLM/tool/error rollups; the timeline has a legend and
  places parallel work by real start time.
- The trace waterfall is hierarchical (`span → step → LLM/tool`); `LLMCall`
  records the owning step so nested calls land under the right row.
- The sequence card is a native **causal chain** (runtime → agent → step →
  LLM/tool → commit) with Mermaid kept as an export source; clicking an event
  focuses and outlines its span in Tree/Waterfall.
- `Transcript` uses Context insertion order by default (the order replay
  restores); pass `order_key=` for explicit sorting.
- `MessageSpec.meta` can add fields (such as generated image paths) to
  `Transcript.state()` history payloads.
- Replayed commits stamp artifacts with the commit timestamp, so append-log
  reloads preserve dialog order.
- Provider and tool modules are imported lazily where possible; `reactifact`
  import is materially lighter.
- `runtime/` and `context/` public import paths are unchanged; internals are
  split into services.

### Fixed

- Append-only session reload no longer groups all user messages before all
  assistant replies in typed transcripts.
- Repair chat history restores generated design previews (and their lightbox)
  after a page reload.
- Repair design-choice now regenerates options for “не нравится ни один /
  сделай ещё” instead of repeating “Выберите номер варианта”.
- Rejected option prompts exclude previous names; offline mode returns an
  honest message instead of silently repeating the same options.
- Tracing SQLite/Postgres row mapping and serialization are shared through
  `tracing/_shared.py`.
- Trace detail no longer issues the same load-more page request twice.
- `pyright` is clean for the package/examples scope, and `import-linter`
  reports no broken contracts.

### Deprecated

- `Produce`, `ProduceCall`, `@produce`, `Agent.produces`.
- `Step.reacts_to`/`@step(reacts_to=...)` — use `consumes`.
- `Step.also_creates`/`@step(also_creates=...)` — use the `produces` tuple.
- `Artifact.at/history/diff`.
- Top-level `reactifact.tool_use`, `reactifact.native_tool_use`,
  `reactifact.agent_tool` shims; canonical imports are
  `reactifact.tools.{use,native,agent}`.


## [0.17.2] — 2026-11-07

### Fixed

- **Append-only sessions now persist working-tree artifacts.** `Context.create()`
  (used for each chat turn's user message) does not create a commit, and
  `save_append()` previously wrote only commits/events. After the first snapshot,
  every later user turn disappeared on reload while assistant `FinalResponse`s
  remained. Append entries now carry the current working tree (artifacts,
  relations and insertion order), and `default_session_state()` uses insertion
  order instead of `created_at` (replayed commits get load-time timestamps).

## [0.17.1] — 2026-11-06

### Fixed

- **Postgres trace retention no longer rolls back every export.** `PostgresStore.export()`
  called `_prune_cur()` after the cursor's `async with` block had closed it,
  raising `psycopg.InterfaceError: the cursor is closed` and rolling back the
  inserted run. Retention now runs on the still-open cursor, so pruning and the
  trace insert commit together.
- **SQLite trace export and retention are now atomic.** `TraceStore.export()`
  committed the run before pruning, so a retention failure left the trace
  stored without applying the limit. The insert and `_prune_sync()` now share
  one transaction (with `rollback()` on error), matching `PostgresStore`'s
  still-open-cursor behavior.
- **Postgres retention regression test.** Added coverage for
  `PostgresStore.export()` with `max_runs` set, guarding the cursor-close /
  `InterfaceError` regression that used to roll back every export.

## [0.17.0] — 2026-10-31

### Added

- **Bounded trace reads.** `TraceStore.get()` / `PostgresStore.get()` accept
  `span_limit` (default **500**) and `span_offset`, and `RunTrace` now reports
  `span_total`, `span_offset`, `has_more_spans` and `trace_truncated`. A
  runaway run can be inspected page by page instead of loading every span into
  memory.
- **Write-time trace caps.** `Tracer(store=..., limits=TraceLimits(
  max_spans=5000, max_refs_per_span=50, max_llm_calls_per_span=20))` drops
  excess spans/refs/LLM calls and marks the trace truncated; SQLite/Postgres
  persist the `truncated` flag. These are tracer settings, not
  `RuntimeResources`.
- **Lazy trace UI.** The detail page shell no longer loads the trace or builds
  Mermaid; `GET /api/traces/{id}/diagram` is capped (`max_mermaid_spans=200`),
  the page loads spans in pages (`span_limit`/`span_offset`, UI `load more`,
  max 2000 loaded), and `GET /api/traces/{id}/tags` refreshes annotations
  without re-fetching the whole run.
- **Bounded trace columns.** `column_scan_limit` (default 1000) and
  `max_session_runs` (default 50) cap the spans/runs scanned for
  `TraceColumn(scope="session")`; list rows carry `fields_truncated`.
- **Trace retention and deletion.** `PostgresStore(max_runs=200)` now prunes
  like SQLite; both stores expose `delete_run()` / `delete_session()`, with
  `DELETE /api/traces/{id}` and `DELETE /api/sessions/{session_id}` (under the
  router's auth) and delete buttons in the trace/session UI. This lets a huge
  run be inspected or removed without SQL.
- **Read concurrency guard.** `create_trace_router(max_concurrent_reads=2)`
  serializes heavy trace reads by default.

### Changed

- `RuntimeResources(trace_truncate=...)` is **deprecated** (emits
  `DeprecationWarning`): configure `Tracer(limits=TraceLimits(max_data_chars=…))`
  instead. The old value remains a fallback when `max_data_chars` is unset.
- `TraceStore.get()` / `PostgresStore.get()` are **safe by default**
  (`span_limit=500`); pass `span_limit=None` for a full load in export/CLI
  code that explicitly needs it. `export_traces` is bounded too.

### Fixed

- **Duplicate `on_span` callback.** `RunTracer.record_span()` called
  `tracer.on_span(span)` twice, doubling span delivery to external sinks.

## [0.16.1] — 2026-10-31

### Added

- **Trace UI: explicit agent contract and consume/produce flow.** Each span now
  records the agent's declared `AgentContract` (`consumes`/`produces`/`tools`/
  `priority`) and the concrete `event_artifact_id`. The Work view renders
  labelled `consumes → produces` lists (declared-but-not-run items muted), a
  per-agent `contract` popover, click-to-filter chips, and produces/tools as
  sub-bars under the Timeline.

## [0.16.0] — 2026-10-31

### Added

- **`Consume.by_base(Type)` / `include_subclasses=True`.** A trigger can now
  wake on a marker base's subclasses (`Consume(ChatMessage, …)` fires for
  `UserQuery`/`Answer`) instead of requiring an exact type match. Opt-in, so an
  agent subscribed to both a base and a descendant never double-fires;
  `collect()` already read by `issubclass`.
- **Heterogeneous chat memory.** `ChatMemory(message_types=[UserQuery, Answer])`
  (or a marker base) bounds a thread made of several artifact types;
  `WindowPruner`/`WindowSummarizer` now accept `message_type` as a single type
  *or* a sequence, de-duplicated by artifact id.
- **`Context.request` and request-aware `create_message`.** `ChatAssistant`'s
  `create_message` hook may take `(ctx, text, session_id, request)` (detected
  by arity), and `ctx.request` exposes the turn's mapping during the hook — so
  per-turn metadata (category, tenant, user) reaches the user artifact without
  an app-level `ContextVar`.
- **Tool-loop streaming, redaction, truncation and textual fallbacks.**
  `run_tool_loop` gained `on_event` (`round_start`/`tool_call`/`tool_result`/
  `final`, also published via `Context.announce(kind="agent")`),
  `redact_tool_outputs` (applies `resources.redactor` to tool observations),
  `max_observation_chars` (caps what goes back into the prompt while
  `ToolObservation`s keep the full text), `parse_calls` (a response → calls
  codec) and `fallback` (invoked when a text answer looks like tool-call
  markup). `reactifact.native_tool_use` ships `looks_like_tool_markup`,
  `parse_textual_tool_calls` (DSML/Hermes/XML) and
  `parse_tool_calls_with_textual`; the helpers are re-exported from
  `reactifact.recipes`. `run_tool_loop(retry_tool_errors=True)` retries a
  `ToolError(retryable=True)` up to `tool_retry_attempts` with exponential
  `tool_retry_delay` backoff; retries count as tool executions for
  `Budget.max_tool_calls`.
- **Versioned Context payloads and append-only session persistence.**
  `Context.to_dict()` now carries `format_version`; `Context.from_dict()`
  migrates older payloads (legacy = v1) and rejects a payload from a newer
  reactifact instead of silently mis-reading it. `SQLiteKVBackend` and
  `PostgreSQLKVBackend` implement the new `AppendBackend`: `SessionStore` writes
  a snapshot on the first save (or after compaction/rollback) and then appends
  only the new commits plus the pending-event queue, so a turn no longer
  rewrites the whole Context. `SessionStore(..., compact_every=N)` bounds the
  append log by rewriting the snapshot every ~N saves (default 100; `None`
  disables). `BranchStore` uses the same append path per branch key.
  `FileKVBackend`/`InMemoryKVBackend` keep the full-blob path;
  `examples/repair` now uses the SQLite append store.
- **Trace UI: compact artifact previews with an expand modal.** Large
  read/write bodies are shown as a truncated preview (no nested scrollbars);
  clicking the preview (or its `expand` label) opens the full JSON in a wide
  modal. Tool outputs and produce attribution are visible in the same span.
- **Tool calls are now part of traces and metrics.** `ToolUse` and
  `recipes.run_tool_loop` execute tools through `tools.execute_tool`, which
  records a `ToolRun` (tool, owning produce, latency, ok/error, output size and
  truncated/redacted output; args are opt-in) on the current agent span
  (`AgentSpan.tools`).
  SQLite/Postgres trace stores persist it (auto-migrated `tools` column), the
  dashboard renders a Tool calls section with an expandable per-tool output, OTLP/Langfuse carry it as
  `reactifact.tools` / `langfuse.observation.metadata.tools` and emit a child
  span per tool (placed by `ToolRun.started_at`, so parallel calls overlap),
  and `MetricsTracer` emits `reactifact_tool_calls_total{tool,status}`,
  `reactifact_tool_errors_total{tool}` and
  `reactifact_tool_latency_seconds{tool}`. Args are omitted by default; set
  `RuntimeResources(record_tool_args=True)` to include them (scrubbed by
  `redactor=`). `ToolRun` is exported from `reactifact.tracing`.
- **Typed tool failures and a tool-loop stop reason.** `ToolError(code=,
  message=, retryable=)` + `ToolOutput.failed(...)` give tools a structured
  failure (`ToolObservation.error_info`) while `ToolOutput.error` stays a plain
  string for compatibility. `ToolLoopResult.stop_reason` now reports
  `completed` / `max_rounds` / `budget` / `provider_error` / `fallback`, with
  `error` carrying the provider detail — so an app can route on *why* a loop
  ended instead of treating every empty result the same.

### Fixed

- **Trace UI: the Work section could render empty.** `spanHtml` in
  `tracing/templates/ui_run.html` referenced an undeclared `toolCount`, so the
  first span threw a `ReferenceError` and the whole tree/timeline stayed blank
  even though `/api/runs/{id}` returned spans. Declared it locally and added a
  template regression test.
- **A `RuntimeResources` shared across sessions is no longer mutated by a
  turn.** Per-turn `budget`/`budget_deadline`/`budget_tracker` and the
  `BudgetLLM`/`QuotaLLM`/`RecordingLLM` wrappers are installed on a shallow
  copy of the resources (restored at turn end), so concurrent turns on
  different sessions can't clobber each other's budget or stack LLM wrappers
  on the shared provider. Tracing now installs `RecordingLLM` at turn start
  rather than at `Runtime` construction for the same reason.
- **`run_tool_loop` now honours the turn's `Budget`.** `max_tool_calls` caps
  executed calls (extra calls are reported back as tool errors), while
  `max_seconds` and token/cost limits stop new rounds before the loop falls
  through to the forced answer — matching `ToolUse`'s own loop. Previously the
  recipe ignored `context.resources.budget` entirely, so an app had to wrap
  every tool by hand.
- **Textual tool-call markup is no longer returned as a final answer** when a
  `parse_calls` codec or `fallback` is supplied; a provider that emits
  DSML/XML instead of native `tool_calls` can be normalized or delegated to a
  legacy loop instead of leaking markup to the user.

## [0.15.3] — 2026-10-16

### Fixed

- **`context_hash` no longer varies with wall-clock dispatch/resolve times.**
  `PendingAction.dispatched_at` and `PendingQuestion.resolved_at` are
  transactional *envelope*, not state, and are now excluded from the content
  hash (a per-model `transient_fields` marker). A dispatched outbox run — or a
  resolved HITL turn — now hashes identically run to run, so `verify_run` /
  `reactifact replay --verify` is meaningful for them instead of always
  diverging on the timestamp. The transition itself (`status`/`error`/
  `attempts`, `resolution`) stays hashed, so the fingerprint is still
  tamper-detectable against a recorded value.

## [0.15.2] — 2026-10-07

### Added

- **Produce-level tracing (`AgentSpan.produces`).** A trace span now records
  which `Produce`(s) ran within the agent for that event, with how many effect
  operations each authored and its latency — so a multi-produce agent (e.g. one
  that shapes an answer *and* records a side effect) is no longer a black box in
  the trace. Captured via a per-task contextvar in `Agent.execute`, persisted in
  the SQLite/Postgres trace stores (auto-migrated column) and shown in the
  dashboard as a `Consume → Produce` flow on each span (trigger artifact →
  produce chips with `+N` authored operations, no-op produces dimmed); the
  agent header aggregates it. The external sinks carry it too: `LangfuseTracer`
  emits a child observation per produce (with its latency, so Langfuse's
  waterfall shows each `Consume → Produce` step) plus the
  `langfuse.observation.metadata.produces` list, and `OTLPTracer` emits a
  `reactifact.produces` attribute (`Name(ops)` list). A produce that raises is
  still recorded — with its partial operations — on the error span, so the
  failing step is visible instead of silently missing. Produce names are readable:
  `Produce.name` uses the class name, the `@produce` function's name, or — for a
  bare `Produce(Model)` used only to widen an agent's allowed `Create` types —
  `Produce[Model]` (an explicit `name=` still wins), so traces no longer show a
  wall of generic `Produce`.
- **`AgentSpan.event_artifact_type`** — the artifact type whose change triggered
  the agent (its matched `Consume`), e.g. `DraftAnswer` vs `FinalResponse` for an
  agent that consumes both. `event_type` alone (created/updated) can't tell them
  apart. Persisted in both trace stores (auto-migrated) and shown on each span;
  Langfuse gets `langfuse.observation.metadata.event_artifact_type` and OTLP gets
  `reactifact.event_artifact_type` (both omitted when empty, so no blank key).

### Fixed

- **Dashboard disclosure carets now point down when expanded.** The `▸` on
  agent, span and LLM-call rows was styled with `details[open]>.caret`, but the
  caret lives inside `<summary>`, so the selector never matched and it stayed
  `▸`; it now rotates to `▾` for every expanded row.

## [0.15.1] — 2026-10-07

### Added

- **`create_chat_router(request_factory=…)` accepts an async factory.** The
  factory may now be `async def` (or otherwise return an awaitable); its result
  is awaited before the turn runs, e.g. to look up the authenticated user with a
  query. The sync form is unchanged.

### Fixed

- **`Runtime.astream` left a pending `queue.get()`/`done.wait()` task.** In the
  event/`done` wait loop the losing future was cancelled but never awaited (and
  `done.wait()` was not cancelled at all when an event won), so closing the
  stream early — a dropped SSE client, an app shutdown — left a task pending and
  printed `Task was destroyed but it is pending!`. Both futures are now
  cancelled and awaited every iteration, and the runner task is settled in the
  generator's `finally`.
- **`Runtime.astream` waited on a cancelled runner without bound.** A misbehaving
  agent that swallows `CancelledError` could hang the caller's disconnect or
  shutdown path; the wait is now bounded (`_CANCEL_GRACE_SECONDS`).
- **`A2A` `message/stream` leaked its run on client disconnect.** The server's
  stream generator `create_task`d the run but had no `finally`, so a dropped
  client left the run executing (burning tokens) and pending at loop shutdown
  (`Task was destroyed but it is pending!`). The generator now cancels and
  awaits the run when closed early, and the in-process task store is bounded
  (`_MAX_TASKS`, evicting the oldest terminal task).
- **`ChatAssistant.stream` leaked per-turn resources when opening failed.** A
  callable `resources=` builds a fresh instance per turn; if the store failed to
  open the session (or the runtime could not be built) it was never closed.
  `_open`/`stream` now close it on that failure path.
- **`EventHub` subscriber queues were unbounded.** A subscriber that never drains
  could grow memory without limit; the queue is now bounded and drops the oldest
  status hint when full.

## [0.15.0] — 2026-10-06

### Added

- **`create_chat_router(request_factory=…)`.** The chat router can now map the
  incoming FastAPI `Request` into the per-turn `request=` mapping that
  `ChatAssistant.stream` accepts (e.g. the authenticated user for
  ACL/identity-aware runs). Without it the turn runs with `request=None`, as
  before — existing callers are unaffected.

## [0.14.2] — 2026-10-05

### Fixed

- **Trace dashboard respects its mount prefix.** `create_trace_router`'s pages
  (`/traces`, `/traces/{id}`, `/sessions`) embedded root-absolute URLs
  (`/api/traces`, `/traces`, `/sessions`, `/traces/assets/app.css`), so a router
  mounted with `include_router(prefix=…)` (or run behind an ASGI `root_path`)
  served a UI whose links and `fetch` calls escaped the prefix. The templates
  now use a `__BASE__` placeholder filled per request from the mount prefix, so
  the dashboard works at any mount point (and is unchanged at the root).

## [0.14.1] — 2026-10-01

### Added

- **`ChatAssistant(dispatcher=...)`.** The canonical chat layer now passes
  `dispatcher=`/`on_dispatch_error=` through to the `Runtime` it builds for each
  turn, so an agent that records `effects.act(...)` intents has them delivered
  from a chat turn (once per stable id, after the commit) instead of left
  `pending` with only the no-dispatcher warning. `quick.chat_agent(...)` gains
  the same two arguments (`reactifact.runtime.DispatchErrorHandler` is the
  callback type).

## [0.14.0] — 2026-10-01

### Added

- **A2A (Agent2Agent) client and server.** `reactifact.a2a` speaks the A2A
  JSON-RPC binding (v0.3 shape) in both directions, with no new dependency (the
  client uses `httpx`; the server, FastAPI from the `web` extra, is imported
  lazily). Client: `A2AClient` (Agent Card, `message/send`, `message/stream`,
  `tasks/get`, `tasks/cancel`) and `A2AAgentTool`/`a2a_tool` — a reactifact
  `Tool` so an `LLMAgent` can delegate to a remote agent. `remote_agent(...)` /
  `A2ARemoteProduce` — a remote agent as a **first-class scheduled node** (the
  analogue of LangGraph's `A2ARemoteGraph`): it consumes a local artifact, calls
  `message/send`, produces a local artifact, and maps a remote `input-required`
  to a local `PendingQuestion` (resume continues the same remote task). Server:
  `create_a2a_router(agents, ...)` builds an Agent Card (skills from each
  agent's `produces`) and a JSON-RPC endpoint where a `Task` is one conversation
  — a `message/send` seeds via `create_message`, runs the agents to a fixpoint,
  and replies via `reply`; a paused HITL run maps to `input-required` and the
  next message with the same `taskId` resumes it; `message/stream` emits the
  working task and a status update per `context.announce()` progress event over
  SSE. Docs in `docs/en|ru/a2a.md`. Verified against the **official `a2a-sdk`
  client** (the SDK resolves our Agent Card and gets a completed task from
  `message/send`); `a2a-sdk` is a test-only dependency (its own `a2a` group),
  the runtime stays on `httpx` + FastAPI. The `examples/a2a` app demonstrates it
  end to end (serve, call directly, schedule as a node, HITL) with no LLM or
  network.
- **Outbox for outbound side effects.** A produce no longer performs external
  I/O (a notification, a webhook, a deploy) directly:
  `effects.act(kind=..., key=..., payload=...)` records a `PendingAction`
  intent under a stable id (`action:{key}`), and `Runtime(dispatcher=...)`
  performs every committed-but-undispatched action **after** the commit — once
  per stable id, recording `dispatched` (or `failed`, then re-raising) as state.
  `flush_pending_actions()` drains it without a generation (e.g. after
  `merge()`); the runtime keeps a turn alive until the outbox is empty. Replay
  reconstructs the record without running the runtime, so it never re-sends; a
  retried produce re-derives the same id and creates no second intent; two
  branches that reach the same action share the id and merge to one — dispatch
  bookkeeping (`status`/`dispatched_at`/`error`) is excluded from the three-way
  merge signature, so a mixed dispatched/pending pair converges instead of
  raising `MergeConflict` — and the `dispatched` side wins whichever branch is
  the merge target, so a merge never re-sends an already-sent action — while a
  changed `kind`/`key`/`payload` still conflicts. `PendingAction` and `Context.pending_actions()`/
  `mark_dispatched()`/`mark_failed()`/`retry_action()` are exported;
  `replay_summary` and `python -m reactifact replay` report
  `dispatched`/`pending`/`failed` action counts. Delivery remains at-least-once
  (a crash between the send and the `dispatched` commit re-runs it), so the
  dispatcher must honor `idempotency_key` — stated, not hidden. The offline
  `examples/outbox` demo walks seven cases: commit→dispatch, re-derivation,
  same-generation duplicate, merged branches, replay, failure→retry, and an
  app-owned retry wrapper around the dispatcher. A failed dispatch bumps
  `PendingAction.attempts` and fires `Runtime(on_dispatch_error=action, exc)`
  before re-raising; `retry_action` resets `attempts`. The framework runs **no
  background relay** — the next `arun()` or an explicit
  `flush_pending_actions()` drains the outbox, and retry/backoff policy stays
  with the application (deliberately not a workflow engine).
- **Correlated structured logging.** `reactifact.logging` (exported as
  `configure_logging`/`get_logger`) turns on structured logs under the
  `reactifact.*` namespace — silent until configured (a `NullHandler` by
  default, never `basicConfig`), human-readable or `json=True`, with
  `configure_logging(level=..., stream=...)`. Every record carries the turn's
  correlation fields (`run_id`/`session_id`/`generation`/`agent`, plus the
  request's `request_id`) so a line ties back to the exact run/agent; app code
  adds fields with `bind(...)`. The runtime emits `run started`/`run finished`
  and `action dispatched` at `INFO`, generation/agent completion at `DEBUG`,
  and failing agents/dispatches at `WARNING`. Logs are metadata only — no
  artifact data or prompt contents. `examples/starter_app` shows it in a real
  lifespan (`LOG_LEVEL=…`, `LOG_JSON=1`) alongside a `GET /api/ready` readiness
  probe backed by `active_runs()`.
- **Hard turn deadline, graceful shutdown, in-flight registry.**
  `Budget.max_seconds` is now a hard per-turn deadline: the runtime cancels the
  generation in flight (a hung LLM call is actually stopped) instead of only
  checking between generations, leaves the cancelled trigger batch unconsumed
  for a resume, and ends with `RunOutcome.BUDGET_TIME_EXCEEDED`.
  `Runtime.request_stop()` stops at the next generation boundary
  (`RunOutcome.STOPPED`; the current generation still commits), and
  `Runtime.ashutdown(timeout=…)` waits for the turn, force-cancelling after the
  timeout. Shared `RuntimeResources` are closed by the host app, never by the
  runtime. `reactifact.runtime.active_runs()` / `cancel_run(run_id)` expose the
  process's in-flight turns read-only (readiness/ops; in-process only), and
  `Runtime.in_flight` reports whether it is running.

### Changed

- `Budget.max_seconds` is enforced **hard** (behavior-visible, non-breaking): the
  runtime now cancels the generation in flight when the deadline passes, instead
  of only checking between generations, and ends the turn with
  `RunOutcome.BUDGET_TIME_EXCEEDED`. A run that previously overshot a hung LLM
  call now stops on time. See [release.md](docs/en/release.md#upgrading).
- Logging stays **silent by default** (a library `NullHandler`); nothing is
  emitted until `configure_logging()` is called.

### Docs

- `patterns.md` (EN + RU) gains an **Outbox: external side effects** recipe,
  and `effects.md`/`durability.md`/`replay.md`/`api.md` (EN + RU) document
  `effects.act`/`PendingAction`/`Runtime(dispatcher=...)`; the
  `reactifact`/`reactifact-agents`/`reactifact-observability` skills are
  updated too. `durability.md` (EN + RU) also gains an **Outbox in production**
  checklist (idempotent dispatcher, periodic drain, app-owned retry,
  observability), stating that the framework ships no relay by design. The example count is now stated once (**twenty-three**) across
  `examples.md`, `index.md` and `quickstart.md` (EN + RU) and the constitution's
  demo list, replacing the disagreeing subset counts (14/15/16/17).
- `durability.md` (EN + RU) states plainly that artifact types do **not** need
  registering — the persisted id is the qualified name by default, resolved by
  import on load. It lists the only three reasons to `register_type` (rename/
  move, aliases, migration), notes the `TYPE_ID` classvar shortcut, and calls
  out the one caveat: a model that is not importable in a new process
  (`__main__`, a notebook, `<locals>`, `pydantic.create_model`) needs an
  explicit `type_id`.

## [0.13.0] — 2026-09-28

### Added

- **Online evaluation over live traces.** `reactifact.eval.online` scores
  *finished* runs sampled from a `TraceStore` with the same `Evaluator`s as
  offline evaluation, writing the verdicts back as tags (pass → `eval`, fail →
  `eval:failed`) for the dashboard, plus metrics
  (`reactifact_online_eval_runs_total`, `reactifact_online_eval_score`).
  `OnlineEvalConfig` controls sampling (`sample_rate`/`strategy`/`seed`),
  filters, tags and `reference_fn`; `online_evaluate(store, config)` runs one
  batch and `OnlineEvaluator` schedules it (`run_once`, `run_forever`,
  `on_report`). Because a trace is truncated, the **source** decides what is
  scoreable: `trace_source()` scores the `RunTrace` itself (typed path via
  `trajectory_match`, `output_present`, `no_errors`; unusable metrics are
  skipped, never a false zero), while `context_source(run_fn)` rehydrates the
  full `Context` for exact text/`core_metrics`/judge scoring. Ships a FastAPI
  router (`create_online_eval_router`: run/report/summary, lazy import) and the
  CLI `python -m reactifact eval <traces.db>`. Docs in `docs/en|ru/eval.md` and
  the `reactifact-eval` skill. The `devops` example demonstrates it:
  `examples/devops/online_eval.py` scores served runs with trace-level
  `routed`/`routed_to` evaluators and `web.py` mounts
  `create_online_eval_router` next to the trace dashboard.
- **Trust & safety: guardrails, authorization and quota.** Three opt-in,
  library-level layers on `RuntimeResources`, acting on typed artifacts and
  resource access (deterministic, testable) rather than around model messages.
  `reactifact.guardrails.GuardrailPolicy` runs ordered checks on every
  agent-produced `Create`/`Update`: `PIIGuardrail` (redacts via any `Redactor`),
  `InjectionGuardrail`, `DenyListGuardrail`, `SizeGuardrail`, the generic
  `PatternGuardrail`, with `on_violation="block"` (raises `GuardrailViolation`)
  or `"flag"` (records `reactifact_guardrail_triggered_total`). `reactifact.
  authz` adds a `Principal` + capability-based `PermissionPolicy`, enforced by
  the runtime on `run`/`create`/`update`/`delete`, by the tool loop on
  `execute`, and available to produces via `resources.require_authorized(...)`;
  denial raises `AuthorizationError`. `reactifact.quota` adds cross-turn,
  per-principal usage limits (`Quota`/`QuotaTracker`/`QuotaLLM`) — checked at
  turn start (`RunOutcome.QUOTA_EXCEEDED`) and counted through the turn, with
  cache hits free and a pluggable `QuotaStore` (in-process by default). All off
  by default; docs in `docs/en/safety.md` and the `reactifact` skill's
  `references/trust-and-safety.md`. The `devops` example demonstrates it:
  `examples/devops/guardrails.py` defines a custom guardrail (a destructive
  production change must cite a `CHG-` ticket) plus secret redaction, wired
  onto `RuntimeResources` and screening the raw input in `web.py`; run
  `examples/devops/safety.py` for an end-to-end, no-LLM demo.
- **Agent skills for building with reactifact.** The package ships official
  Agent Skills in `reactifact/skills/<name>/SKILL.md` (version-matched, since
  they live in the package), installed into a project with
  `python -m reactifact skills install [--target agents|claude|both]` (also
  `skills list` / `skills show`). Eight skills cover the paradigm end to end:
  `reactifact` (mental model, invariants, working loop, routing, mistakes),
  `reactifact-agents` (produce/consume/effects/provenance), `reactifact-llm`
  (structured output, LLMAgent/HITL, tools, budgets), `reactifact-rag`
  (sources, `fan_out_sources`, recipes), `reactifact-testing`,
  `reactifact-eval`, `reactifact-observability`, and
  `reactifact-from-langchain`. Each has a workflow plus `references/` for
  lookup; every runnable code block is executed in CI by `tests/test_skills.py`
  (`# not-run` marks illustrative fragments), so the examples cannot rot. A
  root `AGENTS.md` points library contributors at the skills and the repo
  commands.
- **Prometheus metrics, dependency-free.** `reactifact.metrics` adds a tiny
  in-process collector (`Metrics`) and a `MetricsTracer` that fills it from the
  tracing hook, plus `create_metrics_router` serving `GET /metrics` (the `web`
  extra). Counters: run/budget outcomes, agent runs, LLM calls/tokens/errors
  and (with `MetricsTracer(metrics, pricer=…)`) cost; histograms: agent/LLM
  latency. `Metrics.render()` emits the Prometheus text exposition directly —
  no `prometheus_client` dependency — and `MetricsTracer` composes with the
  existing sinks (`tracer=[TraceStore(…), MetricsTracer(metrics)]`). Span
  reads/writes/edges also give domain-adjacent counters
  (`reactifact_artifacts_written_total{type,op}`,
  `reactifact_artifacts_read_total{type}`,
  `reactifact_relations_total{relation}`), and `RuntimeResources.metrics` is a
  no-op-until-configured sink so a produce can record app-specific signals
  (`call.context.resources.metrics.increment("route_total", route=…)`).
- **Dataset evaluation and LLM-as-judge.** `reactifact.eval` grows from the
  deterministic metric core (§56) into a full offline-evaluation layer, with no
  hosted store. `Dataset`/`Example` hold `inputs` + optional
  `reference_outputs`/`metadata` (content-hashed `version`, `.json`/`.jsonl`
  loading); `evaluate(dataset, target, evaluators, summary=…)` runs a target
  over every example — the target may return a `Context`, a
  `reactifact.testing.ScenarioResult` (read via `.context`/`.trace`), an
  outputs mapping or a `RunResult` — and scores it. An `Evaluator` is any
  callable `EvalInput -> Feedback | bool | float | {key: score} | list | None`
  (`None` skips, never a silent zero); `from_metric` wraps the scoring metrics,
  `trajectory_match(mode, steps=…)` matches a run's typed path
  (`strict`/`unordered`/`subset`/`superset` over `agents`/`events`/`reads`/
  `writes`). `llm_judge` (plus `judge_correctness`/`judge_relevance`/
  `judge_faithfulness`) turns any `LLMProvider` into a judge with tolerant JSON
  parsing, `continuous` scores, `choices` snapping and reference-based grading —
  composable with `CachingLLM`/budget/metrics and faked with `FakeLLM`.
  `EvalReport` gains `aggregate()`/`passed()`/`assert_passed()` (the CI gate,
  `EvalFailure`), summary evaluators (`summary_pass_rate`, `summary_mean`) and
  `assert_eval`. `reactifact.eval` is now a package; the existing
  `EvalCase`/`run_suite` metrics API is unchanged.
- **Provider resilience: exact LLM cache and failover.** `reactifact.cache.
  CachingLLM` keys every `complete()` by the whole request (model, messages,
  temperature, …) and answers a repeat without calling the provider — no
  tokens, no latency; an optional `KVCache` over any `KVBackend` persists it.
  A hit is marked (`raw={"reactifact_cache": "hit"}`) so `BudgetLLM` does not
  charge it. Deliberately not semantic (an approximate match would answer a
  different question) and `stream()` is uncached. `reactifact.routing.
  RouterLLM` tries providers in order and falls back on failure
  (`should_fallback=` — e.g. `retryable_only` — and `on_fallback=`); only
  `complete()` fails over. Both are drop-in provider wrappers, composable:
  `resources.llm = CachingLLM(RouterLLM([openrouter_llm(), groq_llm()]))`.
- **Stable artifact type identity (schema evolution).** `reactifact.types`
  decouples the persisted type string from Python's module layout:
  `register_type(Model, type_id=…, aliases=[…], migrate=…)` makes a model
  rename/move — or a field rename — no longer break loading old sessions,
  commits, events or recordings. `type_id_of` / `resolve` / `migrate_payload`;
  the default id stays the qualified name and pre-registry payloads keep
  loading, so it is fully backward compatible. Applies to `Artifact.data_type`,
  `Create`/`Update.data_type` and `Event.artifact_type`.
- **Multi-turn conversations on typed artifacts.** `reactifact.recipes.
  conversation` adds `Conversation` — generic over *your* message model (any
  model with `role`/`text`; `ConversationMessage` is a ready default) — with
  `create_turn`/`add_message`/`transcript`/`turn_count`/`conversation_state`,
  so apps stop hand-rolling a chat log and a prompt builder. For the common
  case of *separate* question/answer types, `Transcript` + `MessageSpec`
  render several typed turns (with per-type role and an optional renderer for a
  non-text assistant payload) into one `Message` list, leaving the artifacts
  untouched. `ChatMemory` on
  `ChatAssistant` wires bounded memory: `keep` (prune the raw thread via
  `WindowPruner`), `summarize`+`summary_type` (a growing digest via
  `RollingDigestSummarizer`), and `compact_commits` (`Context.compact` — bounds
  history without touching artifacts, safe for correlated/typed messages). The
  `repair`/`devops`/`knowledge` examples use `compact_commits` to bound
  long-lived sessions. Docs: a new [Multi-turn & chat](docs/en/chat.md) page
  (EN + RU) mapping the LangGraph pieces to reactifact, plus a minimal offline
  [`examples/chat`](examples/chat) demo of the single-model recipe.
- **Context compaction.** `Context.compact(keep_commits=…, keep_versions=…)`
  bounds a long-lived session: it collapses commits older than the last
  `keep_commits` into a baseline snapshot (and optionally trims each artifact's
  retained version history). The absolute `version`/`head_id` are preserved, so
  `context_hash`, commit version numbers and pending-trigger resume are
  unchanged. It is irreversible — `checkout`/`diff` below the baseline raise
  (`Context.compacted_at` reports it) — and it does not evict artifacts (the
  memory recipes still own that). `Artifact` gained an absolute `version`
  counter decoupled from `len(history)` so trimming history never changes
  `context_hash`; the baseline is persisted in `Context.to_dict`/`from_dict`,
  copied by `clone`/`branch`, and `CommitLog` replays correctly across it.
- **Token and cost budgets.** `Budget` gains `max_tokens` (total prompt +
  completion over the turn) and `max_cost`, with `RunOutcome.budget_tokens_
  exceeded` / `budget_cost_exceeded`. Usage is counted by the runtime itself
  (`BudgetLLM` + `BudgetTracker`), independent of tracing — which is optional
  — so `RunStats` now reports `prompt_tokens`/`completion_tokens`/`cost` even
  without a tracer. Streaming is counted too: `LLMResponseChunk` carries an
  optional `usage` (the OpenAI-compatible base asks for it via
  `stream_options`, and Anthropic/Gemini surface it), and a token/cost budget
  stops the *next* generation or tool-loop step — an in-flight call may
  overshoot by one, like `max_seconds`. Cost needs an injected
  `RuntimeResources(pricer=…)` (`reactifact.pricing`); the framework ships no
  built-in price table on purpose. `ScenarioReport` gained `cost` (computed
  from the same pricer).
- **Sessions persist pending triggers, so an interrupted run resumes after a
  process restart.** `Context.to_dict()`/`from_dict()` now carry the event
  queue (`Event.to_dict`/`from_dict`), and a session-backed runtime saves once
  at each generation boundary *after* consuming its batch — settled
  generations included — so the saved queue is consistent: an already-consumed
  trigger is not replayed, and one whose consumer never ran is. Reopening a
  session and calling `arun()` continues from where it left off instead of
  seeing an empty queue. At-least-once: a produce that had already committed
  may run again, so use stable ids for idempotent produces. `context_hash`
  still excludes the queue (it is transient state, not provenance).
- **`reactifact.testing` ergonomics: provenance assertions, sync API, golden
  snapshots, `explain()`, an opt-in pytest plugin, and richer fault injection.**
  - Provenance is now testable directly: `result.artifacts(Answer).linked(
    "supported_by", Evidence)` and a `RelationAssertions` group
    (`result.relations.has/none/count/outgoing/incoming`) assert on the
    artifact graph's edges, not only artifact fields.
  - `ScenarioLab.run_sync(...)` / `Scenario.turn_sync(...)` mirror the async API
    (like `Runtime.run`), and `ScenarioResult.explain()` / `Scenario.explain()`
    dump the whole run (artifacts, relations, path, tools, LLM, errors).
  - Golden snapshots: `assert_golden_file(context, path)` seeds the snapshot
    when it is missing (or `update=True`/`$REACTIFACT_GOLDEN_UPDATE=1`) and
    fails on drift; `result.assert_golden(path)` / `scenario.assert_golden(path)`
    wrap it, plus `result.context_hash`.
  - Fault injection grew stubs and precision: `stub_tool`/`stub_resource`
    (`returns`/`side_effect`, `unittest.mock`-style), and `fail`/
    `fail_resource` gained `when(args)` and `delay` (slow-then-fail).
  - Opt-in pytest plugin (`reactifact.testing.pytest_plugin` via
    `pytest_plugins = [...]`): runs `async def` scenarios without
    pytest-asyncio, maps `ScenarioSkip` to a skip, adds a `scenario_lab`
    fixture defaulting `mode=` to `$REACTIFACT_SCENARIO_MODE`.
  - The `reactifact scenario` CLI renders failures pytest-style: a `FAILURES`
    section, the failing frame from the user's code with its source line, the
    exception, and the run state (`ScenarioResult.explain()`, tracked via the
    new `reactifact.testing.current_result()`); `--no-state` omits the dump.
  - Docs: a new [Testing](docs/en/testing.md) page (EN + RU) with the assertion
    groups, fault/stub reference, record/replay, golden and the plugin.

### Changed

- **Docs build is now strict in CI, and the public API is frozen.**
  `mkdocs build --strict` runs as its own CI job (the `docs` dependency group),
  and every out-of-`docs_dir` link (to `examples/**`, the root `README.md` /
  `CHANGELOG.md`) now points at absolute GitHub URLs. `tests/test_public_api.py`
  pins `reactifact.__all__` and each core submodule's `__all__`, so an export
  can only change deliberately; `docs/en|ru/api.md` §Stability documents the
  freeze, the deprecation window and the 1.0 checklist in `release.md`.
- **OTLP docs cover LangSmith and SigNoz.** The `OTLPTracer` section in
  `docs/en|ru/observability.md` gained copy-paste recipes (endpoints/headers)
  for LangSmith's OTLP ingestion and SigNoz (self-hosted and Cloud) — no code
  change, the tracer already targets any OTLP/HTTP collector. `quota.py`
  coverage rose 85% → 100%.

### Fixed

- **A failing generation no longer silently drops its triggers.** The runtime
  used to `drain_events()` at the start of a generation, so an agent exception
  (default `isolate_errors=False`) — or any error during patch validation /
  commit — left the artifacts created but their consumers unqueued: the next
  `arun()` saw an empty queue and settled at zero runs, losing the work. The
  queue is now read non-destructively (`Context.pending_events()`) and the
  batch is consumed (`Context.consume_events()`) only after the generation's
  patches are committed, so a retry re-runs the work. Events the commits
  themselves emit (the next generation's triggers) are preserved. Paired with
  the session-persisted queue above (see Added), this makes a crashed run
  resume after a restart, not just retry in-process.

## [0.12.0] — 2026-09-25

### Added

- **Configurable artifact columns in the traces table.** `create_trace_router(
  store, columns=[TraceColumn(...)])` adds columns pulled from a run's
  artifacts: each `TraceColumn` names an `agent`, artifact `type` (class or
  name), `direction` (read/write/any) and a dotted `field` (a list step takes
  its first element unless an explicit index is given). Values are computed
  server-side per run and returned in each `/api/traces` item as `fields`
  (`GET /api/columns` lists the labels); the dashboard renders them with a
  per-browser column chooser. `scope="session"` resolves a column as of the
  row's run (every run up to it, chronological; read order reversed so the
  triggering artifact is the most recent and `index=-1` means "latest so far").
  A chat is many runs and a HITL clarify splits one exchange into two (ask
  turn, then resume), so `Question` is the message that started the current
  exchange (shown on the resume row too) and `Answer` the latest reply so far.
  The run page also shows the configured columns as a **Fields** card
  (`/api/traces/{id}` carries `fields`), so the question — and a HITL clarify,
  via a `PendingQuestion` column — are visible when opening a run, not just in
  the list.
  `RuntimeResources(trace_truncate=…)` now controls how much artifact/response
  JSON a trace keeps (`None` = no clip), so deep fields stay resolvable. The
  `devops` example shows the question, the pending clarify question and the
  final answer; `repair` (which now mounts the trace dashboard) shows the
  question, the flow stage, the pending approval and the final answer.
- `ScenarioResult.report` / `Scenario.report` return a `ScenarioReport`: token
  totals (`prompt_tokens`/`completion_tokens`/`total_tokens`), `llm_calls`,
  `tool_calls`, `spans`, `agents`, `errors` and `outcomes` for a turn — or
  aggregated across every turn of a multi-turn `scenario()` — with `to_dict()`
  and a readable `render()`. `result.llm` gained `prompt_tokens` /
  `completion_tokens` alongside `tokens`.

## [0.11.2] — 2026-09-24

### Fixed

- `PostgreSQLKVBackend` could be wedged for good by a single cancelled query:
  a client dropping a streaming turn cancels the session save mid-flight, which
  leaves the shared libpq connection busy/aborted, and every later session
  read/write then failed (`InFailedSqlTransaction`, or "another command is
  already in progress" — surfacing as a 500 on `DELETE /api/runs/{id}`). Each
  statement now drops the connection and retries once on any `psycopg` error,
  so the store self-heals instead of staying poisoned.

## [0.11.1] — 2026-09-24

### Fixed

- The trace router's `/api/traces/export` handler broke OpenAPI schema
  generation: its `-> JSONResponse` return annotation is an unresolvable forward
  ref (the module uses `from __future__ import annotations` and imports fastapi
  lazily inside `create_trace_router`), so `/openapi.json` and `/docs` raised
  `PydanticUserError`. The route now declares `response_model=None`.

## [0.11.0] — 2026-09-23

### Fixed

- `RunTrace.duration_ms` was carrying seconds (`time.monotonic()`), so the
  dashboard showed every run as `0 ms` and the Langfuse run span ended ~1000×
  too early. It is now milliseconds, the same unit as `AgentSpan.latency_ms`
  (`RunStats.duration` stays seconds and is documented as such).
- The Mermaid viewer failed with `mermaid.initialize is not a function`:
  recent `mermaid@11` dists no longer expose the `window.mermaid` global. The
  loader now uses a pinned UMD build (`11.6.0`) with the jsDelivr ESM bundle as
  a fallback.
- The Mermaid diagram now fits the full block width (small diagrams are scaled
  up, wide ones down, and centred) and stays crisp: fit/zoom resize the SVG
  itself instead of CSS-scaling a rasterised layer, so text is no longer blurry.

### Docs

- README and the docs landing (`docs/en/index.md` + RU) now lead with a
  **Celery-shaped, event-driven framing** for Python developers: a task wakes on
  a typed artifact (not a message you push or an edge you draw), with a
  task/queue/chord/retry/result-backend → reactifact mapping table and the honest
  caveat that it's single-process today. Reproducibility, provenance and audit
  are presented as what you get *on top* of that model. `why-reactifact.md`
  (EN+RU) opens with the same "if you know Celery" model before the design
  argument.
- The `fintech_audit` hero (pain → proof) with real figures and a
  `context_sha256`, a trimmed deterministic-produce snippet, and two recorded
  GIFs (`vhs`, from committed `.tape` scripts) live under "On top: a provable
  answer": a short top-of-funnel one (`docs/img/fintech-audit-short.gif`, ~88 KB,
  from `fintech-audit-short.tape`) on the README/landing, and the full
  `docs/img/fintech-audit-demo.gif` (from `fintech-audit-demo.tape`) in
  `examples.md` (EN+RU) and the example's own README. `examples/fintech_audit`
  gained a `--brief` flag for the compact recording.

### Added

- **Dashboard redesign (app shell).** The trace UI now shares one design system
  (`templates/app.css`, served at `/traces/assets/app.css`): a collapsible left
  sidebar (Traces / Sessions, persisted, drawer on mobile), a sticky topbar with
  breadcrumbs, a unified card/section style, stat tiles on the run page, a
  filter bar with removable active-filter chips, a floating bulk-action bar (no
  layout shift), sticky table headers with horizontal scroll, tag "+N" overflow,
  skeletons/empty states, toasts, and a system-aware theme with a smooth
  transition. All three pages were rebuilt on it.
- **Trace review annotations.** The trace dashboard is now a review surface:
  open a run, tag it (`bad-prompt`, `hallucination`, `needs-review`, …) with an
  optional note describing what to fix, and filter runs by tag later. Tags are
  reviewer annotations stored by the sink — never produced by the runtime — so
  the immutable `RunTrace` is not rewritten. Both `TraceStore` (SQLite) and
  `PostgresStore` gain `tags`/`run_tags` tables (auto-created + migrated),
  `list_tags`/`tag_runs`/`untag_runs`/`rename_tag`/`set_tag_color`/`delete_tag`,
  tag filters (`any`/`all`) and free-text search over the run list. New models
  `Tag`/`TagAssignment` (+ `RunTrace.annotations`), a managed tag vocabulary
  (rename/recolour/delete across all runs), bulk tagging, per-run token/latency
  rollups, sorting and JSON export. New API under `create_trace_router`:
  `GET/POST /api/tags`, `PATCH/DELETE /api/tags/{name}`,
  `POST/DELETE /api/traces/{id}/tags`, `POST /api/traces/tags[/remove]`,
  `GET /api/traces/export`, plus `tag`/`tag_mode`/`q`/`sort`/`order` on
  `/api/traces`. The dashboard UI (list + run pages) was reworked for the full
  review workflow, with a unified button system and a proper Mermaid viewer:
  one shared loader (previously two), palette-matched light/dark theming that
  re-renders on toggle, zoom / pan / reset / fullscreen controls, a fit-to-width
  default, a loading spinner and an offline fallback that keeps the source
  readable. The list gained URL-synced state (every filter/tag/sort/page is a
  shareable link, with local **saved views**), sortable column headers and a
  sessions view; the run page gained a **Tree ↔ Timeline (Gantt)** toggle that
  shows span start offsets and parallelism (spans now persist `started_at` —
  SQLite + Postgres migration), in-trace search, a raw-JSON view and
  copy-link/copy-JSON actions. New `TraceStore.sessions()` / `GET /api/sessions`
  / `/sessions` page aggregate runs per session. The UI also got production
  polish: loading and fetch-error states with retry on all pages, relative
  timestamps (absolute on hover), correct outcome filters (all four
  `RunOutcome`s), background-tab polling pause, and aria-labels on icon
  buttons.
- Deterministic runs and a one-call check. `RuntimeResources(id_factory=…)` (with
  `reactifact.replay.counter_ids()`) gives artifacts created without an explicit
  id stable `Model:0000`-style ids instead of `uuid4`, so an otherwise-unmodified
  app's `context_hash` is reproducible run to run. `reactifact.replay.verify_run(
  build, *, recording=…)` runs a pipeline `repeat` times under a recorded model
  and strict ids and returns a `ReproReport` — `ok=False` (with every diverging
  hash) when something is still nondeterministic (time, randomness, unstable
  ids, order).
- `ScenarioLab.fail_resource(...)` accepts a **typed key** — a class or a
  `ResourceKey` registered via `resources.register(...)` — as well as the
  existing string names (`"llm"`, a source id, `resources.set(name, ...)`), so
  a resource stored typedly can be faulted and restored like any other.

### Fixed

- `reactifact.testing` fault injection now finds tool lists registered as
  **typed resources**. `_iter_tool_lists` scanned only `resources.additional`,
  so after moving to `resources.register(...)` a dynamically-resolved
  `list[Tool]` was invisible to `FaultInstaller` — `result.tools.called(...)` /
  `never_called(...)` silently missed those calls and `lab.fail(tool, ...)`
  had nothing to wrap. It now scans both `additional` and the typed store
  (`RuntimeResources.typed_values()`), de-duping by identity so a list present
  in both is wrapped once.

## [0.10.0] — 2026-09-20

The on-ramp release: a thin `reactifact.quick` facade over the primitives,
first-class audit + reproducible-run tooling, per-run request context and typed
resources, loop-safe provider clients, validated/repairable structured output,
opt-in trace redaction, a migration guide, and four new examples
(`fintech_audit`, `support_copilot`, `repo_agent`, `starter_app`) plus a Colab
quickstart. No breaking changes.

### Docs

- `docs/en/scheduler-semantics.md` (+ `docs/ru/` mirror) — the execution
  contract of `Runtime`: the generation loop step by step (drain → match →
  debounce → order → schedule → budget slice → dispatch → collect → validate →
  commit), termination/quiescence, ordering and concurrency guarantees, budget
  and failure semantics, and an explicit list of what is/isn't deterministic and
  what is deliberately *not* guaranteed. `tests/test_scheduler_semantics.py`
  pins the load-bearing claims so the doc cannot silently drift from the code.
  Added to the docs nav as "Execution model".
- `docs/en/migrating.md` (+ `docs/ru/` mirror) — a migration guide from
  LangGraph / CrewAI / LlamaIndex / plain Python: concept map, a "port one node"
  before/after, state-dict→artifacts, checkpointing/interrupts/RAG/tool loops,
  interop ("don't go all-or-nothing": call reactifact from a node, expose it over
  MCP), an ops mapping and a migration checklist. Added to the nav as
  "Migrating".
- `examples/quickstart.ipynb` — a Colab notebook walking the four `quick` cases
  (offline by default, optional provider cell); "Open in Colab" badges in
  `quickstart.md` and the README.

### Added

- `reactifact.quick` — a thin on-ramp for the common first tasks, as *sugar
  over the same primitives* (not a second framework): `agent(system, schema)`
  (one structured call), `rag(sources)` (retrieval → materialize → answer, with
  `supported_by`/`materialized_from` provenance), `tools_agent(system, tools)`
  (blocking `LLMAgent` or, with `human=True`, reactive `HITLLMAgent`), and
  `chat_agent(agents)` (a configured `ChatAssistant`). Every object exposes the
  real `.agent`/`.agents` and the run's `.context`, so you graduate to
  hand-written produces without rewriting anything. Split into a package
  (`quick.agent`/`quick.rag`/`quick.tools_agent`/`quick.chat` + shared
  `models`/`_shared`), all re-exported from `reactifact.quick`. Every entry
  point takes `llm=<LLMProvider>` (default `from_env()`): `agent`/`rag`/
  `tools_agent` from the start, `chat_agent` now too (it previously only
  accepted a full `resources=`).
- `reactifact.quick` accepts your own artifact models. `rag(...)` takes
  `question_type`/`doc_type`/`answer_type` (defaults `Question`/`Doc`/`Answer`),
  with `doc_factory(context, ref, content)` / `answer_factory(text, docs)` for
  models that don't follow the default fields and `doc_text`/`doc_locator` so
  the prompt and citations know how to read a custom document. `agent(...)` and
  `tools_agent(...)` take `question_type` too. `QuickRAG` is generic in the
  answer type, so `await r.ask(...)` returns `TAnswer | None` (e.g.
  `QuickRAG[MyAnswer]`) with the concrete model preserved statically.
  Provenance (`supported_by`/`materialized_from`) is unaffected by the model
  shape.
- `Effects.create_once_from(source, data)` — idempotent create whose id is
  derived from another artifact (`f"answer:{question.id}"`), folding the
  guard+create ritual into one call; `prefix` overrides the default
  (lowercased model name).
- `reactifact.checkpoints.InMemoryKVBackend` — dict-backed `KVBackend`, the
  zero-config session store (tests/notebooks/short-lived scripts).
- `keyword_score(fold_plurals=True)` — folds English plurals (`refunds` →
  `refund`, `policies` → `policy`), so a singular query term matches a plural
  in the text. `reactifact.quick.rag` uses it for plain-path sources by default.
- `reactifact.redaction` — an opt-in `Redactor` hook (`RuntimeResources(
  redactor=…)`) that scrubs trace text before it reaches a sink: artifact
  `data`, LLM `messages`/`response`, and span/LLM `error`. It never touches the
  live `Context` or persisted sessions (masking the working copy would break
  resume). Ships `RegexRedactor` with conservative defaults (email, US SSN,
  IBAN, `Bearer` tokens, `sk-…` API keys) plus custom `patterns=`; any object
  with `redact(text) -> text` satisfies the protocol. `None` (default) is a
  no-op, so this is non-breaking. A raising redactor is swallowed like a failing
  sink — it can never abort the run.
- `reactifact.audit` — `build_report(context, answer)` walks an answer's
  provenance chain (`supported_by`/`derived_from`/`materialized_from`/…) into a
  verifiable `AuditReport`: content sha256 per artifact, producing author and
  version, the relation edges, and the source locators it rests on;
  `report_to_json`/`report_to_markdown` render it. `context_hash(context)` is a
  sha256 over the run's canonical state (artifacts + relations + version,
  timestamps excluded) — reproducible run to run. `reactifact replay … --hash`
  prints it and `--verify <hash>` exits non-zero on mismatch, so a saved
  session can be checked against a recorded fingerprint offline.
- `examples/fintech_audit` — the audit story end to end: a transactions CSV +
  budget CSV + policy document, figures computed in plain Python (never the
  model), an answer linked to its evidence, and an `AuditReport` +
  reproducibility check. Runs offline, no key.
- `examples/support_copilot` — a grounded support reply with citations, or a
  real escalation: when no document matches, the runtime raises a
  `PendingQuestion` (via `effects.ask`) instead of inventing an answer, and the
  human's answer becomes the reply. Offline.
- `examples/repo_agent` — a coding agent where `git_commit` is
  `@tool(destructive=True)`: the model may decide to call it, but the runtime
  gates execution behind a human approval (`ToolUseHITL`), while safe tools
  (`read_file`, `run_tests`) run freely. Offline (scripted provider, local
  tools).
- `examples/starter_app` — a copy-pasteable FastAPI app covering the four
  `quick` cases (one structured call, RAG with citations, LLM+tools, chat with
  sessions) plus a trace dashboard, with a tiny no-build UI. Provider is
  `from_env()`: offline when no key, OpenRouter (`OPENROUTER_API_KEY`), or any
  OpenAI-compatible endpoint (`OPENAI_BASE_URL`); offline RAG still answers from
  `knowledge/` with citations. Ships `.env.example` and a README.
- `@tool(...)` now has proper overloads, so decorated functions stay typed under
  a strict type checker (`@tool(destructive=True)` no longer reads as an untyped
  decorator).
- Typed, configurable chat SSE contract. `reactifact.chat.ChatEvent.kind` is now
  a closed `Literal["session","status","message"]` (the frame schema is
  introspectable via `ChatEvent.model_json_schema()`), and
  `create_chat_router` accepts `event_names` (rename kinds on the wire),
  `forward_kinds` (emit a subset), `payload_shaper` (reshape a frame) and
  `done_event` (one terminal frame) — so a client with its own vocabulary
  (`status`/`content`/`done`) is configuration, not a forked router. The event
  schema and effective names are published in the route's OpenAPI `responses`;
  defaults are unchanged.
- `PromptTemplate` now only substitutes **identifier-shaped** `{field}`
  placeholders and leaves any other brace run verbatim, so a literal JSON
  example in a prompt (`'Reply with {"name": "..."} for {question}.'`) needs no
  `{{`/`}}` escaping; typos (`{questoin}`) are still missing-variable
  `KeyError`s. `PromptTemplate.hash` / `MessagesPrompt.hash` expose a stable
  sha256 of the template, and `LLMRequest.prompt_hash` is copied onto
  `LLMCall.prompt_hash` by the tracing `RecordingLLM` (set it via
  `structured_llm`/`llm_reply`/`chat_complete*`'s `prompt_hash=`), so prompt
  drift is visible in a trace instead of surfacing as a flaky run.
- Documented and pinned the chat **cancellation contract**: closing the
  `ChatAssistant.stream()` generator (a dropped SSE client) cancels the
  in-flight turn — the `CancelledError` unwinds to `Runtime.astream`'s `finally`
  and stops the runner task, so abandoned turns don't keep burning tokens. A
  regression test now covers it.
- Typed resources: `RuntimeResources.register(Type, instance)` /
  `get(Type)` / `require(Type)` / `has(Type)` read a collaborator back by its
  type instead of a string key + `or None` + duck-typing; `ResourceKey[T]` keys
  two instances of one type (primary/replica, per-tenant), and `require` raises
  a loud early `LookupError` instead of a `None` that fails later. String
  `get`/`set` stay as the `additional` escape hatch.
- Per-run request context: `Runtime.arun`/`arun_once`/`astream` (and
  `ChatAssistant.stream`/`invoke`) take `request=Mapping`, installed for the
  turn and read in produces as `call.request` (or `reactifact.current_request()`)
  — the first-class replacement for a hand-rolled `ContextVar` or a
  `resources`-side dict. It propagates to the generation's child tasks and is
  isolated between concurrent turns.
- `ResourceScope` / `RuntimeResources.scope(factory)` — an `async with` builder
  that creates resources on the current event loop and closes them on exit, so
  loop-bound provider clients (httpx, vector DBs) don't survive into the next
  loop a CLI or pytest uses (`RuntimeError: Event loop is closed`).
- `structured_llm(..., validate=fn, repair=fn, prompt_hash=…)` — a domain-rule
  check on top of the JSON schema: a `validate(model) -> bool` rejection is
  retried like a parse failure, with `repair(invalid_or_None, last_reply) -> str`
  supplying the retry instruction (defaults provided); exhaustion returns the
  same honest `None` with `on_error("validation_error")`. The same two hooks are
  on `json_schema_llm` (for `dict`/JSON-Schema output), and `StructuredLLM`
  carries them too.
- `recipes.run_tool_loop(context, *, system, user, tools, max_rounds=…,
  parallel=True, mandatory=…)` — the opt-in native tool-calling loop over
  `native_tool_use`: bounded rounds, parallel tool execution, a nudge until a
  mandatory tool runs, and a forced final answer when rounds run out; returns a
  `ToolLoopResult` (final text, OpenAI-format transcript, `ToolObservation`s).
  A recipe, not a core primitive — ignore it and compose `native_tool_use`
  yourself if the shape doesn't fit.
- `reactifact.testing` golden-run helpers — `capture(context, trace=…)` freezes
  a `GoldenRun` (`audit.context_hash` + every `LLMCall.prompt_hash`),
  `assert_golden(...)` fails on drift, and `replay_resources(recording)` gives a
  `RuntimeResources` whose llm replays a recording, so a real run becomes an
  offline, deterministic regression.

### Fixed

- Providers, `WebSource` and the OTLP/Langfuse sinks no longer cache one
  `httpx.AsyncClient` for the whole process. A client is bound to the event loop
  it was created on, so reusing a long-lived provider across loops (pytest's
  per-test loops, repeated `asyncio.run`, uvicorn reload) raised
  `RuntimeError: Event loop is closed` on the second use. The client is now
  created lazily **per running loop** (a new `reactifact._httpx.LoopBoundClient`,
  used by `OpenAICompatProvider`/`...Embedder`, `AnthropicProvider`,
  `GeminiProvider`, the image/speech/video providers, `WebSource`,
  `OTLPTracer`, `LangfuseTracer`); `aclose()` closes the current loop's client.
  `RuntimeResources.scope(...)` remains the recommended explicit lifecycle.
- `reactifact.quick`'s `.context` is a real `Context` from construction, not
  `Context | None`. Reading it after `ask()` (`r.context.list_artifacts(...)`)
  no longer gets flagged by a type checker (the run still replaces it).
- `examples/repair` no longer loops on «Уточните, пожалуйста: площадь» forever.
  Fact extraction was LLM-only, so with no provider configured (the offline
  demo) `room_type`/`area`/`budget` were never filled and the collect stage
  re-asked forever; and with a model, a plainly-stated «10 метров» sometimes
  came back with `area` null. Added a deterministic `parse_facts` (Russian
  units: «10 метров»/«10 м»/«10 м²» → area, «300 тысяч»/«50к» → budget,
  «потолок 2.7 м» ≠ area), used when no model is configured and to fill fields
  a configured model left unset — without masking a genuine model failure.

## [0.9.1] — 2026-09-18

### Fixed

- Tracing is now best-effort by contract: a sink that is unreachable (Langfuse
  down, Postgres refusing connections), a custom `Tracer` callback that raises,
  or a malformed trace payload no longer propagates out of `Runtime.arun()` /
  `astream()`. Every tracer call site (`on_turn_begin` / `on_span` /
  `on_turn_end`, the `RecordingLLM` recorder, and the span ref builders) catches
  and logs the failure, then continues — the business run completes normally.
  `CompositeTracer` and `Tracer` isolate per member/sink, so one failing
  observer never blocks the others from receiving the trace.

## [0.9.0] — 2026-09-18

### Added

- `reactifact.native_tool_use` — OpenAI-style native tool-calling
  (`message.tool_calls`), as three composable functions, not a parallel
  loop class: `tools_payload()` (builds the OpenAI `tools=[...]` array
  from `Tool`s), `parse_tool_calls()` (extracts `message.tool_calls` from
  a raw provider response), `native_complete()` (one native turn — sends
  raw OpenAI-format messages via `LLMRequest.extra`, the existing
  escape hatch for provider-specific wire shapes, _and_ as a best-effort
  typed rendering via `LLMRequest.messages` — `tool_calls`/`tool_call_id`
  dropped, since `Message` has no field for either — so a provider that
  doesn't know this module's `extra` convention still sees a real
  conversation instead of an empty list; honest `None` on no
  provider/a failed call, matching `structured_llm`). A reactive,
  `ToolUseHITL`-shaped loop around these (persisted round history, a
  destructive-tool approval gate) was built and then deliberately cut —
  see the module docstring for why: no concrete use case has needed it
  yet, only the plain request/response step these functions cover.
- `reactifact.structured.json_schema_llm` — structured output against your
  own JSON Schema (`dict` or JSON string) instead of one derived from a
  pydantic model, for a schema that must match specific text verbatim or
  express something pydantic can't. Sends the stricter native
  `{"type": "json_schema", ...}` response-format mode (vs.
  `structured_llm`'s weaker `{"type": "json_object"}`); same
  retry/backoff/honest-`None` contract. Returns a plain `dict`, not a
  validated model.
- `reactifact.structured.chat_complete` — a raw multi-turn chat completion:
  `messages` (your own history, `Message` or plain role/content dicts) in,
  `response.text` exactly as returned out, or `None` on an honest failure.
  No envelope, no schema, no retry — for callers that already build their
  own message arrays from domain artifacts and just want the wire call.
- `reactifact.recipes.memory.RollingDigestSummarizer` (+
  `llm_digest_summarizer`) — the other bounded-memory shape: found missing
  while porting a langgraph app whose `SummarizeNode` kept one growing
  digest of everything older than a raw tail, rather than `WindowSummarizer`'s
  per-round checkpoints. Once the conversation passes `trigger` messages, it
  folds everything older than `window` into a single digest artifact —
  rewriting it from the previous digest text plus the newly stale messages —
  and deletes the folded messages itself; `WindowPruner` alone can't stand
  in for this, since it deletes without folding first and loses the content
  instead of condensing it. Two things that same porting turned up before
  release, both fixed here rather than shipped and patched later:
  `message_type` accepts a type _or_ a sequence of types (a conversation
  built from more than one artifact model, e.g. `Question`/`FinalResponse`,
  not just one `Msg`); and `summarize`/`fallback` receive the stale
  artifacts as a raw list, never a string the recipe rendered for you — a
  caller with its own role/content prompt builder writes its own rendering
  instead of round-tripping through a format the recipe would otherwise
  impose. `llm_digest_summarizer` is the opt-in text-flattening default for
  callers who don't need that.
- `reactifact.recipes.cleanup.EphemeralCleanup` (+ `PrefixedEphemeralCleanup`)
  — deletes a turn's/thread's "scratch" artifacts once a terminal artifact
  exists for their shared correlation key, replacing the same hand-rolled
  `Produce[Terminal]` subclass every multi-stage app had been writing to
  keep `Context` (and anything that checkpoints it, e.g. `SessionStore`)
  from growing unbounded. `PrefixedEphemeralCleanup` pre-builds the common
  `f"{prefix}:{correlation_id}"` id shape.
- `reactifact.recipes.identity.SeedIdentity` — writes per-request data (an
  authenticated user, a tenant id, ...) from a `contextvars.ContextVar` set
  right before `ChatAssistant.stream()`/`.invoke()` into an ordinary,
  create-or-refresh artifact each turn, instead of a `resources`-side dict
  keyed by `session_id` that never gets checkpointed. `ChatAssistant`'s
  `resources=`/`create_message=` now optionally accept the turn's
  `session_id` (`resources=lambda session_id: ...`,
  `create_message=lambda ctx, text, session_id: ...`), detected from each
  callable's own arity so the pre-existing zero/two-arg shapes keep working
  unchanged.
- `Produce.also_creates` — declares extra artifact types a single produce's
  own body writes (`self.effects.create(Bar(...))` inside an
  `artifact_type = Foo` produce), so `Runtime._validate_patch_types` allows
  it without an inert second `Produce(Bar)` placeholder added to the
  agent's `produces` list purely to widen that set.
- `Runtime`/`ChatAssistant` `session_save_policy="per_turn"` — one
  `session.save()` after the whole turn completes instead of the default
  one-per-commit, for pipelines that routinely produce several commits per
  turn and don't need crash-resilience at every single one.
- `reactifact.structured.chat_complete_full` — like `chat_complete`, but
  returns the whole `LLMResponse` instead of just `.text`, for a caller that
  needs `.finish_reason` (e.g. to retry only a token-cap truncation) or
  `.usage`; same honest-`None` failure contract. `chat_complete` is now
  built on top of it.
- `reactifact.testing.EventAssertions` (`result.events`/`scenario.events`)
  — asserts on `context.announce()` progress events captured for the
  duration of a scenario run via `context.subscribe()`. Closes the
  "node status" assertion gap the testing harness's own docstring had
  noted as dropped from v1 for lack of a faithful reactifact analog.
  `FaultInstaller` also now wraps dynamically-resolved `list[Tool]` values
  in `RuntimeResources.additional` (a produce's own tool-calling loop, e.g.
  via `reactifact.native_tool_use`), not just the static per-`Produce`
  tool dicts it already covered.
- `Consume(wakes=bool)` (default `True`) — a `Consume` with `wakes=False`
  still feeds `Agent._collect_inputs()` but never contributes to
  `Agent.triggers`, i.e. "read this as input, don't wake up on it" (an
  agent that should run when a `Question` arrives but also wants
  `ConversationHistory` as input, without re-running once per history
  artifact). Found while reviewing the framework's own core design end to
  end: this is the one real, recurring reason a declarative
  (`consumes`/`produces`) agent used to reach for `Agent`'s separate
  `triggers=` override, which otherwise has to be kept in sync with
  `consumes` by hand. `triggers=` itself is unchanged and not deprecated —
  the imperative style (an `Agent` subclass overriding `run()` directly,
  with no `consumes` at all) still needs it, since there's no `Consume` to
  attach a condition to there; the framework's own `tests/test_runtime.py`
  is exactly that style, and finding it is what stopped an earlier, wider
  draft of this change that removed `triggers=` outright.
- `TokenBudgetContextBuilder(min_keep={type: count})` — reserves a costed
  type's top-`count`-ranked instances a slice of the budget _before_ the
  shared greedy fill runs over everything else, so a high-volume type
  sharing the same budget (many `Evidence`) can't crowd out a low-volume
  one that still has real content (the single triggering `Question`,
  older than a pile of freshly-ranked `Evidence`). Complements
  `exempt_types` (for a type with _no_ real content, e.g. a pure
  wake-up marker) rather than replacing it — `min_keep` items still count
  toward `max_tokens`, they're just guaranteed a reserved slot instead of
  being left to rank order. Closes the one specific case the module's own
  "known limitation" docstring had flagged as unsolved.
- `reactifact.consume.CorrelatedConsume` — fires (and feeds inputs) only for
  a correlation key where every type in `require` is present and every type
  in `forbid` is absent, e.g. an approval gate waiting on a `Report` and its
  answered `PendingQuestion`, correlated by `thread_id`. Without it, that
  condition had nowhere declarative to live: `Consume.condition` only ever
  sees the single artifact matched by its own type, never a _different_
  type's instance to correlate against — the real cases seen so far (that
  approval gate; a plan step waiting on its prerequisite `StepResult`; not
  re-filing a `HelpdeskTicket` a thread already has) all hand-rolled the
  correlation _inside_ `produce()`, exactly the logic `consumes` exists to
  keep out of there. `JoinConsume(*parts, key=...)` and
  `AbsentConsume(artifact_type, absent_type=..., key=...)` are thin
  factories over it for the two common single-purpose shapes (`require`-only
  and one-`require`-one-`forbid`) — started as two separate classes, unified
  into one mechanism once both turned out to be the same "group by key,
  check who's in the group" scan with a different pass/fail rule; unifying
  also unlocked combining both at once ("required present _and_ forbidden
  absent" together), which neither original class could express without
  nesting one inside the other. Listens to every `require` type's own
  CREATED/UPDATED events (not `forbid` types'), so the agent wakes up
  regardless of which required type completes the group last — takes any
  number of `require` types (`>= 1`), not just two, verified live against a
  three-type join. Required two small, backward-compatible core extensions
  to get there: `Trigger.context_condition(artifact, context)`, alongside
  the existing per-artifact-only `condition`, since a correlation condition
  fundamentally needs to look at _other_ artifacts, not just the one the
  event is about — and `Consume.collect(context)`, replacing the per-type
  loop that used to be inlined in `Agent._collect_inputs()`, so
  `CorrelatedConsume` (and any future non-single-type `Consume`) can
  override how it contributes to an agent's inputs, not just how it
  triggers.
- `Consume(debounce=bool)` (default `False`) — when several events in the
  same generation would each independently wake an agent via this
  `Consume` (a fan-out step creating five `Evidence` artifacts in one
  commit, five separate `ARTIFACT_CREATED` events), collapses them into a
  single run instead of five. Unlike `JoinConsume`/`AbsentConsume`, this
  couldn't be built as a `Consume` subclass alone: collapsing needs to
  compare _other_ events in the same drained batch, which is state only
  `Runtime` has — `Consume`/`Trigger` (new `Trigger.debounce` flag) just
  carry the setting, `Runtime._arun_once_impl` does the actual collapsing
  (last matching event in the batch wins) before the `max_runs` budget
  check, so a debounced run correctly costs one against the budget, not
  five. An agent with a mix of debounced and non-debounced matching
  triggers for the same event is treated as non-debounced for that event —
  debouncing only kicks in when nothing about the match demands immediacy.
  New `Agent.matching_triggers()` (`matches()` is now `bool(...)` of it)
  is what lets `Runtime` see _which_ triggers matched, not just whether
  any did, to check the flag.

- `Produce(reacts_to=...)` — the input-side mirror of `also_creates`: an
  agent with several `consumes` and several `produces` runs _every_ produce
  on _every_ matching event by default, since `Agent.execute()` has no idea
  which of an agent's several `Consume`s a given produce actually cares
  about — every produce ends up guarding itself by hand at the top of its
  own body (`if event is None or not isinstance(context.get(event.
artifact_id).data, TheOneTypeICareAbout): return None`). Declaring
  `reacts_to = (TheType,)` moves that guard to the class declaration
  instead; `Agent.execute()` now skips calling `produce()` at all for an
  event none of `reacts_to` matches (exact type equality against
  `event.artifact_type`, same convention as `Trigger.artifact_type` — not
  `issubclass`, that's a `Context.list_artifacts()` convention for a
  different purpose). `None` (the default) is unrestricted — today's
  behavior, unchanged, so this is purely additive. Considered
  `Produce[ReactType, CreateType]` (a second generic parameter) instead —
  rejected: `Generic[A, B]` enforces exactly two type arguments at class
  _definition_ time, so every existing single-argument `Produce[Foo]`
  subclass across this repo's own examples/tests, and any downstream
  product, would fail to import, not just fail a type check. Two produces
  sharing one `artifact_type` (the same output) but different `reacts_to`
  (different triggers) is also why this can't just reuse `artifact_type`
  for both directions — the case that motivated this in the first place was
  exactly that shape, a `FinalizeWithDocuments`/`DirectFinalize`-like pair
  both producing the same result type from two different upstream events.

### Breaking

- `produce()` now takes exactly one argument, `call: ProduceCall`, instead
  of the individually-recognized `(context, inputs, event=None)` parameters
  (class-style) or by-name-sniffed `(context, inputs, event, effects)`
  (`@produce`-decorated functions). `ProduceCall` carries `.context`/
  `.inputs`/`.event`/`.effects` (identical to the old parameters/
  `self.effects`) plus a new `.trigger` field: the already-resolved artifact
  behind `.event` (what `context.get(event.artifact_id) if event is not
None else None` used to compute by hand in nearly every produce body).
  One object, not a growing list of individually-recognized parameter
  names, was chosen deliberately over extending the by-name signature
  sniffing further (which already covered `event`/`effects`, and would next
  have needed to cover `trigger` too): every field is now visible from an
  editor's autocomplete on `call.` without cross-referencing which
  parameter-name combination does what, and the shape no longer changes
  every time a new capability is added — a real design cost, weighed
  against breaking every existing `Produce` subclass and `@produce`
  function in this repo (updated across `reactifact/`, all of `examples/`,
  and all of `tests/` in this same release) and any downstream user's code.
  `self.effects` is unchanged on class-style `Produce` (kept for produces
  that don't want to thread `call` through helper methods) — only the
  `produce()` signature itself changed.
- `.trigger` is a real guarantee, not best-effort convenience, whenever the
  produce also declares `reacts_to`: for a CREATED/UPDATED/STALE event,
  `Agent.execute()` now skips calling `produce()` entirely if
  `context.get(event.artifact_id)` no longer resolves (the artifact was
  deleted by another agent earlier in the same generation — the same race
  `Trigger.matches()` already documented), so `call.trigger` is never `None`
  when such a produce actually runs, and the body needs no guard at all. A
  DELETED event on the produce's own `reacts_to` type is exempt from that
  liveness requirement — there, `context.get(...)` correctly returning
  `None` _is_ the event, not a race, so the produce still runs with
  `call.trigger` set to `None`, and deletion-reacting code is expected to
  handle that itself (`call.event` still carries `artifact_id`/
  `artifact_type` there, which `call.trigger` necessarily can't once the
  data is gone). Without `reacts_to` (`None`, unrestricted), `call.trigger`
  is still resolved and passed whenever `call.event` is not `None`, purely
  as a convenience — there's no per-type contract for the framework to
  enforce, so it's never a reason to skip the call.
  Considered making `reacts_to` mandatory (so every produce reads as
  explicit about what it reacts to, and `call.event` could be dropped in
  favor of an always-non-`None` `call.trigger`) — rejected: several of this
  repo's own examples (`Combine`/`Finisher`/`Supervisor`-shaped aggregators)
  genuinely react uniformly to more than one type by design, and `call.event`
  carries information after a DELETED event that `call.trigger` structurally
  cannot — dropping it would lose real information for deletion-reacting
  produces, not just remove ceremony.

### Fixed

- `Consume(wakes=False, debounce=True)` now raises at construction instead
  of silently doing nothing — `debounce` only collapses repeat wake-ups, and
  `wakes=False` means this `Consume` never wakes the agent in the first
  place, so the combination had no meaning to begin with.

## [0.8.0] — 2026-09-16

Harness building blocks (approval gate, context budget, inline
verification, sub-agent delegation), three new recipes, a full worked
example composing all of them, Python 3.11–3.14 support, a real docs site,
and a round of concurrency/persistence correctness fixes. No breaking
changes — see [docs/roadmap.md](docs/roadmap.md#next) for why this isn't
`1.0` yet: the new surface (`context_builder`/`verify`/`agent_tool`) needs
a hardening period before it's worth a semver promise, and 1.0's own
stated bar (MCP hardening, more `Source` integrations) isn't met yet.

### Docs

- `docs/roadmap.md` now spells out three explicit API-stability tiers for
  1.0 (Core / "In the box" / Recipes) instead of one flat "the public
  surface" — clarifies where `context_builder`/`verify` (core, since they
  extend `RuntimeResources`), `agent_tool.AgentAsTool` and the
  destructive-tool approval gate ("in the box", same tier as `Tool`/MCP),
  and this release's three new recipes (recipes tier, already covered by
  the existing "freeze the recipes" commitment) each sit.
- A real docs site (`mkdocs.yml`, Material theme) built from the existing
  `docs/en/` tree, deployed to GitHub Pages on every push to `master` that
  touches `docs/**`/`mkdocs.yml` (`.github/workflows/docs.yml`,
  `mkdocs gh-deploy`). EN-only for now; `docs/ru/` already mirrors the
  structure 1:1 and is a locale-switcher follow-up (`mkdocs-static-i18n`),
  not wired into the nav yet. New `docs` optional-dependency group
  (`mkdocs`, `mkdocs-material`); `project.urls.Documentation` now points
  at the site instead of the GitHub file tree.
- `docs/reference.md` — auto-generated API reference (`mkdocstrings[python]`):
  signatures, type hints, and full docstring text rendered straight from
  source for every Core/"in the box" primitive, instead of hand-copied.
  `docs/en/api.md` and `docs/ru/api.md` now link to it.

### Added

- `examples/incident_commander` — a full harness composed in one scenario:
  deterministic keyword classification (`classify_targets`) decides which
  places (k8s, the database) an incident actually touches — not "always
  fork everything" — then each relevant place is investigated
  independently on its own fork and merged back (`Context.branch()`/
  `merge()`, §39-§40), sub-agent delegation (`agent_tool.AgentAsTool`, a
  DBA specialist on the database fork), a token-bounded rolling synthesis
  (`context_builder.TokenBudgetContextBuilder`), a destructive-tool
  approval gate (`tool_use.ToolUseHITL`), and inline verification
  (`verify.Verify`, `provenance_grounded` required) before an incident is
  considered resolved. Orchestration lives in `pipeline.py` (same split as
  `examples/forklab`); runs fully offline via a scripted provider
  (`ToolUseHITL`'s own decision loop has no offline fallback).
- **Destructive-tool approval gate** (`ToolUseHITL`, `tool_use.py`):
  destructive tools are now offered to the LLM instead of excluded outright
  — a `tool_call` targeting one creates a `PendingQuestion(kind="approve")`
  instead of running immediately, and only executes once a human approves.
  New `max_approvals` (also on `HITLLMAgent`) bounds how many times one
  conversation can ask. `ToolUse` (the non-HITL loop) is unchanged —
  destructive tools stay excluded there, there being no pause to gate on.
- `reactifact.context_builder`: `ContextBuilder`/`DefaultContextBuilder`/
  `TokenBudgetContextBuilder` + `TokenCounter`/`HeuristicTokenCounter` —
  Runtime-level policy for ranking/truncating an agent's consumed artifacts
  under a token budget, set via `RuntimeResources(context_builder=...)`.
  Applied inside `Agent._collect_inputs`, so both the runtime's provenance
  (`Runtime._collect_reads`) and an agent's actual produce inputs go through
  the same builder call and stay in sync.
- `reactifact.verify`: `Verify`/`VerificationResult`/`VerificationFailed` —
  inline verification of a live `Answer` using `eval.py`'s ground-truth-free
  `core_metrics`, instead of only after a pipeline finishes. On failure,
  escalates via the same HITL approve flow (`on_fail="ask"`, default) or a
  `VerificationFailed` marker for a regenerating agent (`on_fail="retry"`).
  The pass/fail threshold is a framework-wide default
  (`RuntimeResources.verification_threshold`) any `Verify` can still
  override for itself.
- `reactifact.agent_tool.AgentAsTool` — wraps a sub-agent as a `Tool`:
  delegation runs an isolated, fresh nested `Context`/`Runtime` to
  completion and returns the final answer as the tool result. HITL
  sub-agents are rejected with an explanatory error (an unanswered
  `PendingQuestion` inside the isolated context has no one to answer it),
  not silently returned as empty text.
- Three new `reactifact.recipes`, generalizing the corresponding
  `examples/` demo (side-by-side `main_recipe.py` added to each, alongside
  the original hand-rolled `main.py`):
  - `PlanExecute` — sequential plan → execute → finish; the recipe owns
    ordering, gating each step on its predecessor, idempotent re-entry, and
    completion detection (now also supports several concurrent goals in one
    `Context`, which the ported example did not).
  - `Router` / `ApprovalGate` — classify a request into a route with a
    deterministic fallback, and ask a human to sign off on a report before
    finalizing it; uses `kind="approve"`, the same vocabulary the
    destructive-tool gate and `Verify` use.
  - `ReflectionLoop` — generate → critique → regenerate; the recipe owns
    round-capping, the accept threshold, and completion detection.
- CI now also runs the full suite (tests + mypy) on Python 3.13 and 3.14,
  alongside the existing 3.11/3.12 — `requires-python` was already
  unbounded above 3.11, this just confirms and enforces it.

### Fixed

- CI/release/docs workflows were pinned to `setup-uv`'s `version: "0.5.x"` —
  stale enough that its bundled Python-version index still resolved
  "3.14" to an unstable `3.14.0a5` alpha build instead of the real 3.14
  stable release, which segfaulted importing `pydantic` (an alpha
  interpreter's ABI is not what compiled extensions like `pydantic-core`
  were built against). Bumped to `"0.10.x"` in all four workflow steps
  (`ci.yml` ×2, `docs.yml`, `release.yml`) — not a reactifact bug, a stale
  CI tool pin.
- `Context.list_artifacts(T)` no longer calls `isinstance()` per artifact
  in the `Context` — an incrementally maintained `type(data) -> ids` index
  turns it into a union over the (usually small) set of distinct types ever
  created, still walked in insertion order so ties in a caller's own sort
  key (e.g. `updated_at`) break the same way as before. Was the hottest
  path in the framework: `Runtime._collect_reads`/`Agent._collect_inputs`
  call it for every agent on every matching event.
- `checkpoints.FileBackend.save()` now writes atomically (tmp file +
  rename), matching the neighboring `FileKVBackend`. Previously a process
  killed mid-write (OOM, deploy, `kill -9`) left a truncated file that
  `load()` would fail to parse — the exact failure mode the neighbor
  already guarded against.
- `Runtime.arun()`/`arun_once()` are no longer silently reentrant: a second
  concurrent call on the same `Runtime` instance (e.g.
  `asyncio.gather(runtime.arun(), runtime.arun())`) now raises `RuntimeError`
  instead of racing on shared turn state (`budget`, `outcome`, the deadline
  written into `context.resources`). Use a separate `Runtime` per concurrent
  request (they can share `Context.resources`).
- `Runtime._dispatch`'s parallel fan-out (`max_concurrency`/
  `concurrency_limit`) no longer leaves sibling agent tasks running
  unawaited in the background when one of them raises
  (`isolate_errors=False`, the default): `gather(..., return_exceptions=True)`
  now waits for every sibling to actually finish before the first exception
  is re-raised (unwrapped, same type as before).

## [0.7.0] — 2026-09-14

Pre-1.0 API-freeze cleanup.

### Breaking

- **`Produce(Model, factory=fn)` (deprecated with a `DeprecationWarning`
  since 0.5.0) is removed.** Port any remaining usage to the `@produce(Type)`
  decorator (same return-style signature, plus optional `effects`/`event`
  params) — see [docs/en/effects.md](docs/en/effects.md).

### Fixed

- `Context.merge_from` (and the underlying `merge_context_from`) now keeps
  the original id of an artifact that exists in `other` but not in `target`
  — it previously minted a fresh id for it, silently detaching the merged
  artifact from any relation or reference that pointed at its original id.
- `Trigger.matches`'s second parameter is renamed `workspace` → `context`
  (pre-1.0 API-consistency pass — `Workspace` was the project's old name,
  every other call site already says `context`). Positional-call code is
  unaffected; nothing in the codebase called it by keyword.
- `RuntimeResources.budget`/`.budget_deadline` are now typed fields, set by
  `Runtime` each turn — internally replacing the untyped
  `resources.set("budget", ...)`/`resources.get("budget_deadline")` pair
  `ToolUse`'s inner loop used to read the active `Budget` through. The
  general-purpose `resources.get`/`.set` bag (for your own app resources —
  a catalog, a skills list, ...) is unaffected.

### Added

- `reactifact.tool_use.DeferredToolGroup` + `ToolUse(deferred_tool_groups=)`
  (also `LLMAgent.deferred_tool_groups`): a named group of tools whose
  schemas stay out of the system prompt — only a compact catalog (name,
  description, bare tool names) — until the LLM asks for the group by name
  via a built-in `load_tools` tool. `loader` (an async, zero-arg callable,
  e.g. wrapping `mcp_stdio_tools(...)`) runs at most once per group per
  run. Fixes real context bloat when several MCP servers/tool sources are
  connected at once and most of their tools go unused in any given run.
  `ToolUseHITL`/`HITLLMAgent` don't support it yet — its reactive, resumable
  loop would need "which groups are loaded" as persisted state across
  `produce()` calls, not a local variable; see the class docstring. See
  [docs/en/patterns.md](docs/en/patterns.md#deferred-tool-groups-many-tools-without-the-context-cost).
- `reactifact.tracing.OTLPTracer(endpoint=, headers=, service_name=)`: a
  vendor-neutral tracer sink for any OTLP/HTTP collector (Jaeger, Tempo,
  Honeycomb, Datadog Agent, a local `otel-collector`, ...) — GenAI
  semantic-convention attributes (`gen_ai.*`) plus a `reactifact.*`
  namespace for reads/writes/provenance, no `langfuse.*` keys. Built on the
  same hand-rolled OTLP/HTTP JSON payload `LangfuseTracer` already posts
  over plain `httpx` (factored into `reactifact.tracing._otlp`, shared by
  both sinks) — no `opentelemetry-sdk` dependency, no new extra. See
  [docs/en/observability.md](docs/en/observability.md#otlptracer-any-otlphttp-collector).
- `reactifact.mcp.oauth_client_credentials(server_url, client_id=, client_secret=,
issuer=)`: builds an `auth=` value for `mcp_http_tools` using OAuth's
  `client_credentials` grant (machine-to-machine, no browser/human consent) —
  a thin wrapper over the MCP SDK's own `ClientCredentialsOAuthProvider`,
  defaulting to a new `InMemoryTokenStorage` (pass your own `TokenStorage` to
  persist tokens across restarts). `mcp_http_tools` gained the `auth=` kwarg
  to carry it (alongside the existing `headers=`, for static credentials).
  Scoped to `client_credentials` only — the authorization-code flow needs a
  host-specific redirect/callback handler outside this library's scope; use
  `mcp.client.auth.OAuthClientProvider` directly for that. See
  [docs/en/mcp.md](docs/en/mcp.md#oauth-client_credentials).
- `mcp_http_tools(url, headers=...)`: an optional `headers` kwarg for
  connecting to MCP servers that require auth (e.g. `Authorization: Bearer
...`). Previously there was no way to reach such a server at all over
  streamable HTTP.
- `reactifact.scheduler.relation_balance_metric`: the built-in
  uncertainty-driven `Metric` for `uncertainty_policy`/`Scheduler` (§26).
  Ranks a candidate by how lopsided the `supports`/`contradicts` relations
  are on the artifact its event is about — deterministic, provider-agnostic,
  the same structural signal `examples/medic_lab` computed by hand for its
  report only (`produce/evaluate.py`). `examples/medic_lab` now wires it into
  its own `Runtime(scheduler=medic_lab_scheduler())`, so the most-contradicted
  open hypothesis is actually investigated first, not just ranked highest in
  the final report.

### Docs

- `docs/{en,ru}/concepts.md` §4 (Agent): explicit paragraph on `Agent.run()`
  as the low-level escape hatch — it was only documented in the class's own
  docstring before, easy to miss from the newcomer-facing docs.
- `reactifact/branching.py`'s module docstring now says explicitly that
  application code should call the `Context.clone/branch/merge/merge_from`
  methods, not the module-level `clone_context`/`fork_context`/
  `merge_contexts`/`merge_context_from` functions they delegate to — the
  functions stay exported for building on a `Context` you don't have in
  hand yet (e.g. `BranchStore`'s own load/merge path), not as an equally
  first-class alternative entry point.
- New [docs/en/troubleshooting.md](docs/en/troubleshooting.md) /
  [docs/ru/troubleshooting.md](docs/ru/troubleshooting.md): symptom-first
  ("my agent didn't run" / "ran twice" / "the run stopped early" / "the
  scheduler picked the wrong one") diagnosis guide pointing at the concrete
  tool for each (`reactifact graph`/`reactifact trace`, `RunOutcome`/
  `RunStats`, `context.related`/`context_to_mermaid`, `reactifact.testing`)
  — distinct from `observability.md`, which is a feature list of the tracing
  tooling, not a "you're stuck, here's the fastest path" guide.
- `docs/en/design-notes/adaptive.md` / ru: mentions `relation_balance_metric`
  and its `examples/medic_lab` wiring (was written before that metric
  existed).
- `docs/{en,ru}/comparison.md`: new "Starting from scratch" section — the
  existing "If you're evaluating both" trial assumes a LangGraph/CrewAI
  project to port from; this is the equivalent falsifiable exercise for a
  greenfield reader with nothing to port, ending with an explicit invite to
  report the result on
  [GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions).
- README/`docs/*/sources.md` no longer claim direct-API/keyword/SQL sources
  are shipped ("equally first-class") — only filesystem/CSV/web are today;
  the others are linked to the [roadmap](docs/roadmap.md#next) instead of
  overstated.
- `docs/constitution.md`'s implementation-status appendix refreshed (test
  count, MCP/testing-harness/adaptive-scheduler rows, the `plan_execute`
  canonical port) — it had drifted since `ver 0.2`.
- New "Security model" section in [docs/en/mcp.md](docs/en/mcp.md) /
  [docs/ru/mcp.md](docs/ru/mcp.md): reactifact has no built-in
  authorization primitive (§57 is "planned", not "implemented") — spelled
  out concretely for `create_mcp_server` (read-only context resources with
  no per-field redaction; tools are not sandboxed by MCP exposure).

### Tests

- `tests/test_canonical_ports.py`: a smoke test per canonical port example
  (`reflection`, `map_reduce`, `supervisor`, `summarize`, `time_travel`,
  `plan_execute`) — these were previously only eyeballed by hand, so a core
  API change could silently break the very code the docs point newcomers at
  as reference, without CI ever noticing.

### CI

- `pyproject.toml` now sets `[tool.coverage.report] fail_under = 85` —
  `pytest --cov` (already run in CI) enforces it automatically. Current
  coverage is ~90%; the floor leaves headroom for
  `reactifact/tracing/postgres.py` (intentionally under-covered — its own
  test only checks the graceful-`ImportError` path, `pg` being an opt-in
  extra with no external service in CI) without a per-file carve-out.
- PyPI classifier bumped `3 - Alpha` → `4 - Beta` (`5 - Production/Stable`
  is reserved for the actual `1.0.0` tag, not before).

## [0.6.1] — 2026-09-11

Added `reactifact.mcp` (`mcp` extra, optional — the core stays dependency-free):
`mcp_stdio_tools`/`mcp_http_tools` connect to an MCP server and hand back its
tools as ordinary `Tool`s for `ToolUse`/`LLMAgent`; `create_mcp_server` exposes
reactifact `Tool`s — and, with `context=`, a running `Context`'s artifacts as
two read-only resources — as an MCP server for Claude Desktop, Claude Code, or
another agent. Verified end-to-end over the real MCP protocol (in-memory
transport, not mocked): tool schemas, destructive annotations, tool errors
(`ToolOutput.error` → MCP `is_error`), and context resources all round-trip
correctly. See [docs/en/mcp.md](docs/en/mcp.md).

`LangfuseTracer` now ships spans via OTLP/HTTP (`POST /api/public/otel/v1/traces`)
instead of the legacy `POST /api/public/traces` + `POST /api/public/observations`
REST ingestion, which Langfuse already rejects on v4 self-hosted and sunsets on
Langfuse Cloud 2026-11-16. `LangfuseTracer(...)`'s constructor signature is
unchanged; verified against a real local Langfuse v4 instance (Docker) — spans
land with the correct type (`SPAN`/`GENERATION`), parent/child hierarchy,
token usage, and session id.

PyPI metadata: SPDX `license`, `keywords`, and `classifiers` (Python versions,
Development Status, Topic) now ship in the package, so `reactifact` actually
shows up in PyPI's own filters instead of just full-text search.

Docs: a new [MCP guide](docs/en/mcp.md), a scope note on Skills (instructions
only, deliberately no bundled-script execution — see
[docs/en/recipes.md#skills](docs/en/recipes.md)), a wiring diagram in the
README and [comparison](docs/en/comparison.md), flow diagrams for the
`knowledge`/`devops`/`repair`/`forklab` examples, a CLI demo GIF, and trace
dashboard screenshots in [observability](docs/en/observability.md). Fixed a
hardcoded Russian string in the trace dashboard's own UI (`tracing/templates/ui.html`).

## [0.6.0] — 2026-09-10

Project renamed from `ctxloom` to `reactifact` — the old name collided with
an unrelated, actively developed GitHub project. Package, imports, CLI env
var (`CTXLOOM_SCENARIO_MODE` → `REACTIFACT_SCENARIO_MODE`), docs, and
examples all updated; no functional changes.

## [0.5.0] — 2026-09-08

Performance and correctness pass across the core runtime (staleness
tracking, session persistence, event-loop blocking, a budget-deadline gap in
`ToolUse`, a `ChatAssistant` concurrency race), a breaking trim of the
public API surface down to core primitives, an internal split of `Runtime`'s
tracing and `Context`'s fork/merge logic into their own modules, and the new
`reactifact.testing` scenario harness.

### Breaking

- **`reactifact/__init__.py` now exports only the core surface** — the
  primitives from the README's "Core primitives" section plus tool calling,
  sessions, and the LLM provider protocol (~40 names, down from ~150).
  Eval, tracing, checkpoint/branch backends beyond the in-memory default,
  the chat/web layer, the adaptive scheduler, replay, structured-LLM
  helpers, viz, and prompt templates are no longer re-exported at the top
  level — import them from their own submodule instead, e.g.:

  ```python
  from reactifact.structured import structured_llm
  from reactifact.tracing import TraceStore
  from reactifact.chat import ChatAssistant
  from reactifact.checkpoints import FileKVBackend, SQLiteKVBackend
  from reactifact.eval import EvalCase, run_suite
  from reactifact.llm_agent import HITLLMAgent
  from reactifact.replay import ReplayLLM
  from reactifact.scheduler import Scheduler
  from reactifact.tool_use import ToolUse
  from reactifact.viz import blueprint
  from reactifact.branching import BranchStore
  from reactifact.prompts import PromptTemplate
  from reactifact.streaming import ProgressEvent
  ```

  Nothing moved or was renamed — every symbol still lives in the same
  module it always did; only the top-level re-export was removed. Grep your
  codebase for the names above under `from reactifact import` and repoint them
  at their submodule.

### Performance

- `Context.stale_artifacts()`/`has_stale()`/the internal dependents lookup
  behind `update()` no longer rescan every artifact in the context on every
  call. `CommitLog` now maintains a reverse index (source artifact →
  dependents) and a `producing_commit` lookup incrementally as commits are
  appended, and `Context` keeps an incrementally-updated `_stale` set.
  `producing_commit()` is O(1) instead of an O(commits) reverse scan;
  `stale_artifacts()`/`has_stale()` are O(stale count) instead of O(context
  size). Matters most for long-lived sessions/knowledge bases where a
  context accumulates thousands of artifacts but any one update only
  invalidates a handful of them.

- **`Session.save()` (called after every commit — see `Runtime._commit_patches_to_apply`)
  no longer re-serializes the whole context from scratch each time.**
  `Artifact.to_dict()` is now memoized per `version` (an artifact's full
  history only needs re-encoding once, not on every unrelated save), and
  `CommitLog.to_dict()` is memoized per commit id (a commit is immutable
  once appended). Separately, `FileKVBackend._set_sync` now builds the JSON
  via `json.dumps()` + one `write()` instead of `json.dump(obj, f)` —
  `json.dump()`'s streaming encoder never takes CPython's C-accelerated
  path (only `.encode()`, what `dumps()` uses, does), so for a large
  payload it was walking the entire object graph in pure Python on every
  save. Measured on a session with 3000 accumulated artifacts/commits:
  `Context.to_dict()` 11ms → 1.3ms (cache warm), full `session.save()`
  ~68ms → ~19ms. Both caches are keyed so they can never go stale (version
  number; commit id) and need no manual invalidation.

### Fixed

- **`ToolUse`'s blocking tool-call loop now respects `Budget.max_seconds`
  between its own internal steps.** `Runtime._budget_exhausted()` only
  checks the deadline _between_ agent runs; `ToolUse._loop` makes up to
  `max_steps` sequential LLM/tool round-trips inside one `produce()`, and
  previously only checked `Budget.max_tool_calls` there — a slow provider
  could blow well past `max_seconds` before the runtime ever got a chance
  to see it. `Runtime._begin_turn` now also publishes the computed deadline
  as `resources.get("budget_deadline")`; the loop checks it between steps
  and falls through to the existing forced-answer path, same as hitting
  `max_steps`. `ToolUseHITL` didn't need this — it's already one step per
  reactive turn, bounded by the runtime's own per-generation check.
- **`FileSystemSource`/`CSVSource`/`EmbeddingSource` no longer block the
  event loop.** `asearch()` (what `fan_out_sources` actually calls) used to
  default to calling the synchronous `search()` directly, which walks and
  reads every matching file under `root` — for a large corpus, that stalls
  the whole runtime (every concurrently-running agent) for as long as the
  scan takes. Each now offloads via `asyncio.to_thread`, the same pattern
  `reactifact/checkpoints.py`'s backends already use. `resolve()` on all three
  is offloaded too. `search()` itself is unchanged (still synchronous,
  still directly usable/testable without an event loop).
- **`EmbeddingSource.invalidate()`**: the vector index was built once,
  lazily, and cached forever with no way to pick up files that changed
  under `root` afterward. Now documented as a known limitation, with an
  explicit method to drop the cache and force a rebuild on the next search.
- **`ChatAssistant.stream()`/`.invoke()` now serialize concurrent turns on
  the same `session_id`.** Two overlapping calls for the same session (a
  double submit, a client retry) both used to load the same starting state
  and run independently, and whichever `session.save()` landed last won —
  silently dropping the other turn (§59: no silent data loss). A per-session
  `asyncio.Lock`, created lazily and dropped once uncontended (bounded by
  concurrently-active sessions, not every session_id ever seen), now makes
  the second call wait for the first instead of racing it. Different
  `session_id`s are unaffected — this doesn't serialize the whole assistant,
  only same-session turns. Verified with a concurrent same-session test:
  both turns' messages and derived artifacts persist (previously the second
  `save()` could overwrite the first's). Scoped to `ChatAssistant` — the
  lower-level `run_message` building block (for custom transports/loops)
  has no such guarantee, by design; its own caller owns that story.

### Known limitation (documented, not fixed)

- `ToolUseHITL`'s history/duplicate-question lookups
  (`context.list_artifacts(Observation | PendingQuestion)` filtered by
  `query_id` in Python) scale with the total count of that artifact type
  across _every_ conversation sharing one `Context`, not just the current
  one — `RelationGraph` isn't indexed by `source_id` either, so routing
  through `context.related()` instead wouldn't actually help without also
  indexing that. Only matters if you share one long-lived `Context` across
  many concurrent tool-use conversations instead of the standard
  one-`Context`-per-session pattern (`SessionStore`, every example here) —
  left as a documented trade-off (see the `ToolUseHITL` class docstring)
  rather than done as a drive-by alongside the fixes above.
- `chat.default_session_state` sorts _every_ artifact in the context
  (`ctx.list_artifacts()`, no type filter) on each call — a view-endpoint
  cost (`ChatAssistant.history()` / `GET /api/runs/{id}`), not a per-commit
  one, so left as-is rather than optimized alongside the session-save fixes.

### Changed

- **`Runtime`'s tracing plumbing moved to `reactifact.tracing.RunTracer`.**
  Span/trace building (`ArtifactRef`/`RelationRef`/`AgentSpan`/`RunTrace`
  construction), the `RecordingLLM` wrap of `resources.llm`, and the
  task→agent attribution that wrap needs were previously interleaved with
  `Runtime`'s dispatch loop (`_artifact_ref`, `_write_refs`,
  `_relation_refs`, `_read_refs`, `_record_llm`, `_agent_by_task`, ...).
  They're now one collaborator (`RunTracer`, a no-op when no tracer is
  configured) that `Runtime` calls into at a few points
  (`begin_turn`/`record_span`/`write_refs`/`relation_refs`/`end_turn`).
  `Runtime` drops from 640 to ~490 lines and is now just the dispatch loop;
  no public behavior changes (`Runtime.tracer` stays a public attribute,
  `runtime.arun()`/`astream()`/`Tracer`/`CompositeTracer` are unaffected).
  Internal-only rename, not covered by the API-surface breaking change
  above: nothing here was ever part of the public API.

- **`Context`'s fork/merge algorithm moved to `reactifact.branching`.**
  `clone()`/`branch()`/`merge_from()`/`merge()` used to carry the full
  three-way-merge implementation (~180 lines) inline in `context.py`,
  reaching into `_artifacts`/`_relations` directly. That logic is now
  `clone_context`/`fork_context`/`merge_context_from`/`merge_contexts` in
  `reactifact/branching.py`, next to `BranchStore` (which already persisted
  forks, just didn't own their semantics). `Context.clone()/.branch()/
.merge_from()/.merge()` are now one-line delegations — same signatures,
  same behavior, including the pre-existing quirk where `merge_from()`
  mints a fresh id for an artifact absent from the target (not "fixed" as
  part of this move — a real behavior change belongs in its own change).
  `MergeConflict` moved with the algorithm: `reactifact.branching.MergeConflict`,
  still re-exported as `reactifact.MergeConflict` — code importing it from
  `reactifact.context` directly (nothing in this repo did) would need to
  switch to `reactifact.branching` or the top-level import. `context.py` drops
  by ~150 lines; conflict messages now say `target=`/`other=` instead of
  `self=`/`other=` (cosmetic — no test or example asserted on the old
  wording).

### Added

- **`reactifact.testing`**: a scenario-based behavioral testing harness for agent
  pipelines. `ScenarioLab`/`Scenario` (`reactifact scenario` CLI) seed artifacts
  into a fresh `Context`, run a `Runtime` to completion, and return a
  `ScenarioResult` with chained assertions (`.artifacts(...)`, `.tools`,
  `.path`, `.llm`, `.errors`). `Scenario` (`lab.scenario()`) supports
  multi-turn conversations on one shared `Context`, for flows that need
  several rounds to reach the state under test.
- Tool fault injection (`lab.fail(tool_name, error, times=None)`) and
  generic resource fault injection (`lab.fail_resource(name, error,
method=None, times=None)`) — the latter fails the LLM, the embedder, a
  named source, or any `resources.set(...)` value via a duck-typed
  reflection proxy (`reactifact/testing/mock.py`) that correctly handles sync,
  async, and async-generator methods.
- Record/replay LLM wrapping (`reactifact/testing/record.py`, reusing
  `ReplayLLM`) and a `@scenario` registry (`reactifact/testing/registry.py`)
  for discovering and running scenarios via `reactifact scenario <module>...`.
- Assertion sugar: `ArtifactAssertions.equals/.contains/.field_in`,
  `PathAssertions.any_of/.times`, `ToolAssertions.called_any`.
- Worked examples: `examples/repair/scenarios/`, `examples/knowledge/scenarios/`.

## [0.4.0] — 2026-09-04

Work since 0.4.0-rc1 — internal cleanup, dedupe, and an async-native
checkpoint/session/branch layer. First stable (non-rc) release.

### Breaking

- `Produce(Model, factory=fn)` is deprecated (`DeprecationWarning` on
  construction): it predates `@produce`, only supports `(context, inputs[,
event]) -> Model | list | Patch | None`, and cannot see the effects slot.
  Still works for existing code; the canonical styles going forward are the
  `Produce` subclass and the `@produce` function.
- Sessions, branches and checkpoints are now **async**: `Session.save`/
  `.delete`, `SessionStore.{save_session,load_session,has_session,
list_sessions,delete_session,open}`, `BranchStore.{save_branch,load_branch,
list_branches,delete_branch}`, `Context.{save_checkpoint,load_checkpoint,
to_kv,from_kv}`, and `replay_context` are all `async def` — call them with
  `await`. `KVBackend`/`CheckpointBackend` and every implementation
  (`File*`, `SQLite*`, `PostgreSQLKVBackend`) follow the same interface
  change; a new `aclose()` releases held connections.

### Added

- **Async checkpoint backends**: `FileKVBackend`/`FileBackend` offload
  blocking file I/O via `asyncio.to_thread`; `SQLiteKVBackend`/
  `SQLiteBackend` share one persistent connection (WAL + `busy_timeout=5000`)
  serialized by an `asyncio.Lock` instead of reconnecting on every call;
  `PostgreSQLKVBackend` moves to psycopg's native `AsyncConnection`. Fixes
  the connection-per-operation overhead and the missing lock-wait timeout
  that could raise `sqlite3.OperationalError: database is locked` under
  concurrent writers.
- `reactifact/cli/` package: `graph`/`context`/`trace`/`replay`/`branch` are now
  one module each (`add_parser()` + handler) instead of living in a single
  334-line `__main__.py`, which is now a thin entry point.
- `_openai_compat_llm()`/`_openai_compat_embedder()`/
  `_openai_compat_speech()`/`_openai_compat_transcriber()` factory builders
  (`providers/chat.py`, `providers/speech.py`) — the one implementation
  behind every OpenAI-compatible vendor. New vendor coverage verified
  against each vendor's docs: `openrouter_embedder`, `openrouter_speech`,
  `groq_transcriber`, `together_embedder`, `fireworks_embedder`,
  `qwen_embedder`, `nvidia_embedder`. `mistral_llm`/`mistral_embedder` now
  use the same factory instead of hand-rolled env/auth resolution — all 13
  OpenAI-compatible vendors are consistent.
- Retry/backoff (`providers/_retry.py`, `with_retry()`): 429/5xx and
  transport errors now retry with exponential backoff on every network call
  across the package (chat, embeddings, image generation + its URL-fetch
  fallback, TTS, transcription, all four video providers). 4xx is never
  retried; streaming calls are not retried (can't replay already-yielded
  chunks).
- `Runtime(isolate_errors=True, on_agent_error=...)`: one agent's exception
  can skip that agent's patch instead of aborting the whole `arun()`/
  `astream()` — default stays fail-loud. Isolated errors get a traced
  `AgentSpan(error=...)` and count toward `RunStats.errors`.
- `on_error(reason, exc)` hook on `structured_llm`/`llm_reply`/
  `StructuredLLM`, called right before the honest `None` fallback — lets
  callers distinguish "offline" from "the provider is down" without
  changing the `None`-returning contract.
- `effects.upsert(data, id=...)` and `effects.create_once(data, id=...)` —
  explicit names for create-or-refresh and the "already done" idempotency
  guard every `produce` used to hand-roll. `effects.ask(...)` gained an
  optional `id=`.
- `RuntimeResources.aclose()` (duck-typed, closes `llm`/`embedder` if they
  support it) — fixes a real leak where `ChatAssistant` with a callable
  `resources=` built a fresh provider + HTTP client every turn and never
  closed the previous one.
- `providers.from_env(**overrides)`: the `OPENROUTER_API_KEY` → else
  `OPENAI_BASE_URL` → else `None` selection every example hand-rolled as a
  local `build_llm()`.
- `recipes.find(inputs, Model)`/`recipes.find_all(inputs, Model)` — pick the
  typed artifact(s) out of a produce's `inputs` without repeating
  `next(... isinstance ...)`; adopted across the `llm_ladder` examples.
- `recipes.WindowSummarizer`/`recipes.WindowPruner`/`recipes.llm_summarizer` —
  bounded conversation memory (periodic summarization + pruning) as two
  parametrized `Produce`s, generalized from `examples/summarize/main.py`
  (which now uses them instead of its own hand-rolled Summarize/Prune pair).
- `docs/{en,ru}/comparison.md` — reactifact vs LangGraph/CrewAI, feature by
  feature, and an explicit "where reactifact is not the right choice" section.
- `docs/{en,ru}/api.md`: a **Stability** section spelling out the pre-1.0
  SemVer contract — public API is `reactifact.__all__` (and each submodule's own
  `__all__`), everything importable-but-unexported (e.g.
  `reactifact.relations.RelationGraph`, `reactifact.commit_log.CommitLog`) carries
  no compatibility guarantee, and breaking changes are always called out in
  `CHANGELOG.md` even pre-1.0.
- `tests/test_cli.py`: the `reactifact/cli/` package (extracted this release)
  shipped with 0% test coverage — now covered end to end (parser wiring,
  `graph`/`context`/`replay`/`branch`/`trace`, happy paths and the shared
  "store not found" error path).
- `tests/test_checkpoints_concurrency.py`: a concurrent-writer regression
  test for `SQLiteKVBackend`, the scenario the WAL/`busy_timeout` fix above
  targets.

### Changed

- `Context` split: `RelationGraph` (`reactifact/relations.py`) and `CommitLog`
  (`reactifact/commit_log.py`) extracted out of the 754-line `Context` god
  object — same public API and behavior, verified against the full suite
  and forklab's branch/merge/conflict path byte-for-byte.
- `SessionStore`/`BranchStore` no longer hand-roll their own
  `to_dict()`/`from_dict()` round-trip over a `KVBackend` — both delegate to
  `Context.to_kv`/`from_kv`.
- `tool_use.py`: `ToolUse`/`ToolUseHITL` extracted a shared `_ToolLoopBase`,
  removing a byte-for-byte duplicated `_run_tool` and init boilerplate.
- Examples: explicit `build_llm()` instead of `llm_from_env()`; manual
  `PendingQuestion` reconstruction replaced by `ctx.resume()`;
  `medic_lab`'s `Consume(condition=...)` replaced by
  `Consume.by_status(Hypothesis, "open")` for consistency with sibling
  examples.
- Docs (EN+RU) synced: `Runtime(isolate_errors, on_agent_error)`, `on_error`,
  `RuntimeResources.aclose()`, `effects.create_once`/`upsert`,
  `providers.from_env`, `retry_attempts`, the new vendor factories, the
  async session/branch/checkpoint API, and produce-style guidance.

### Fixed

- `llm_from_env()`/`embedder_from_env()` silently dropped
  `temperature`/`max_tokens`/`timeout`/`transport`/... overrides instead of
  forwarding them to the provider.
- `VideoProvider.poll()` no longer aborts a multi-minute job on a single
  transient `fetch()` failure — it waits for the next interval and returns
  an honest failed `VideoResult` only once the deadline passes.
- `session.save()`/`store.open()`/`assistant.history()`/
  `store.delete_session()` were being called synchronously from inside
  already-`async` chat/web request handlers (`chat.py`, `web.py`, the
  `medic_lab` example router) — silently blocking the event loop on every
  turn. Now real `await` calls against the async session API.
- `reactifact/__init__.py`: 15 public names (eval + replay helpers) were
  importable but missing from `__all__`, so `from reactifact import *` and
  doc/IDE tooling silently dropped them.
- Minor example bugs across `knowledge`, `map_reduce`, `medic_lab`, and
  `repair` produces: a stale re-query re-running the same filter twice
  instead of reusing an already-scoped list, a `Combine` produce that
  cross-joined chunks against summaries instead of a direct id lookup, a
  dead local re-alias, and a duplicated existence check in `repair`'s
  `CollectStage`.
- `SQLiteKVBackend`'s bootstrap (`journal_mode=WAL` + `busy_timeout` pragmas
  on first connect) could itself raise `sqlite3.OperationalError: database is
locked` when several backends opened the same brand-new file at once —
  changing journal mode is an exclusive operation SQLite does not always
  retry through the busy handler. The one-time bootstrap now retries with
  backoff; the hot-path `execute()` was already correctly serialized.

## [0.4.0-rc1] — 2026-09-02

Minor release — provider-level generation defaults + explicit provider wiring.

### Breaking

- `LLMRequest.temperature` no longer defaults to `0.7` — a `None` now means
  "omit the field, let the provider apply its own default" instead of
  "use `0.7`". Same call shape, different generation behavior, no error
  raised. Pass `temperature=0.7` explicitly (per-call or on the provider) if
  your code relied on the old implicit default. See "Upgrading" in
  [docs/en/release.md](docs/en/release.md).

### Added

- **Provider-level `temperature` / `max_tokens`** — the defaults live on the
  provider instance (`openai_llm(..., temperature=0.7, max_tokens=2048)`), any
  per-call value overrides them, and a `None` at both levels omits the field so
  the API applies its own default. `LLMRequest.temperature` is now `float | None`
  (was a hard-coded `0.7`), ending the 0.7-vs-0.0 drift between call sites.
- Applied across the stack: `structured_llm` / `llm_reply` /
  `LLMAgent` / `HITLLMAgent` / `ToolUse` accept `temperature`/`max_tokens`
  (default `None` = provider default). `OpenAICompatProvider`, `AnthropicProvider`
  and `GeminiProvider` follow the same resolution order
  (call → provider → omit); Anthropic always sends `max_tokens` (API requires
  it, default `4096`).
- **Image provider defaults** — `OpenAICompatImageProvider` takes `n`/`size`/
  `quality` in the constructor; `generate(prompt, size=...)` overrides per call,
  unset fields are omitted.

### Changed

- **Explicit providers in examples** — demos no longer use `llm_from_env()`.
  Each defines a local `build_llm()` picking `openrouter_llm(...)` or
  `openai_llm(...)` explicitly (with `max_tokens=2048`) and returning `None`
  offline. `openai_llm`/`openrouter_llm` now tolerate `base_url`/`model` as
  `None` (defaults applied) and return `None` without a key, so demos stay
  offline-capable.

---

## [0.3.2-rc1] — 2026-09-02

Patch release on top of 0.3.1.

### Added

- **Cоnfigurable structured completions** — `structured_llm` / `llm_reply` /
  `StructuredLLM` now accept `temperature` and `max_tokens` (defaults stay
  `0.0` / `2048`, backward compatible) for non-zero-`temperature` models or
  longer generations.

---

## [0.3.1-rc1] — 2026-09-01

Patch release on top of 0.3.0.

### Fixed

- **Async tracing end-to-end** — `Tracer.on_turn_end`, sink `export`/`query`/`get`
  are now async. `TraceStore` (SQLite) bridges its core via `asyncio.to_thread`.
- **`PostgresStore` read support** — was write-only (`export`); now also `query`/`get`,
  and the schema grew the `relations` jsonb column to match SQLite. Uses
  `psycopg.AsyncConnection` per operation.
- **`create_trace_router` accepts any `TraceReader`** — the dashboard now works
  against `PostgresStore(dsn)` directly, not just SQLite.
- **`LangfuseTracer` is async** (`httpx.AsyncClient`); `RecordingLLM` unchanged.
- **CLI `reactifact trace` awaits** the async store.
- Exported `RelationRef` from `reactifact.tracing`.

### Changed

- Docs (`api.md`, `observability.md`, EN/RU) describe the async interface and the
  Postgres-backed dashboard.

---

## [0.3.0-rc1] — 2026-09-01

Third release candidate — "build your agent in minutes" surface: a ready
app-facing chat layer, a zero-subclass agent factory, and a furnished CLI.
The runtime itself is unchanged (still reactive/effect-driven); this release is
about the ergonomics around it.

### Added

- **Chat layer** — `ChatAssistant` (`reactifact.chat`): session-persisted turns
  (`stream`/`invoke`/`history`) driven by hooks (`agents`, `user_message`,
  `reply`, `session_state`, `create_message`, `tracer`); transport-agnostic
  building blocks (`run_message`, `default_session_state`).
- **Web router** — `reactifact.web.create_chat_router(assistant)` mounts the
  canonical SSE chat contract (`/api/chat/stream`, `/api/runs/{id}`, `health`,
  delete) on _your_ FastAPI app. FastAPI is imported lazily with a readable
  `pip install "reactifact[web]"` error when the extra is missing.
- **Error resilience** — the chat layer never leaks a 500: runtime crashes,
  failing reply hooks and session-open errors degrade to a fallback `message`
  (`error: true`) and are logged via the `reactifact.chat` logger.
- **`create_agent`** — constructor-style agent factory: `Agent` is a thin
  container, no subclassing needed for the common case.
- **Function produces with effects** — `@produce(…)` functions may declare an
  `event`/`effects` parameter (recognized by name) and author the same slot as
  `self.effects`; return-based produces still work.
- **`Context.latest(type)`** — the most recent artifact of a type.
- **Zero-run diagnostic** — a run where no agent reacted prints a one-time hint
  (agents present / consumed types) instead of failing silently.
- **CLI friendliness** — `reactifact` with no args prints a welcome + how-to,
  `reactifact --version` reports the release.

### Refactored

- **Examples** — `knowledge`, `research`, `devops`, `repair` web layers rebuilt
  on `reactifact.chat` + `create_chat_router` (~60% less code each; domain hooks
  only). medic-lab/forkLab stay custom by design.

---

## [0.2.0-rc1] — 2026-08-31

Second release candidate — the framework API is stable at the `0.2` surface,
now ready for wider adoption.

### Added

- **PostgreSQL session backend** — `PostgreSQLKVBackend` (behind the `pg`
  extra): sessions stored in the same Postgres as the application.
- **Readable optional-dependency errors** — `reactifact._extras.require_extra`:
  missing `pg`/other extras now say
  `pip install "reactifact[pg]"` / `uv sync --extra pg` instead of a bare
  `ModuleNotFoundError` (applies to the Postgres KV and trace sink).

### Internal

- **CI** — GitHub Actions: checks + wheel smoke (`ci.yml`) and release-on-tag
  (`release.yml`).
- **Release process** — `docs/en|ru/release.md` (versioning, changelog,
  build/verify/publish) and the `reactifact` console script.

---

## [0.1.0-rc1] — 2026-08-31

First release candidate — the framework is ready for early adoption in
real projects. Everything runs offline (deterministic fallbacks) or with an
LLM via `.env`.

### Added — core

- **Effects authoring (§24)**: `Produce` writes `self.effects.create/update/
link/ask/resume` and returns `None`; the runtime compiles the effect set into
  one atomic `Patch` (commit, events, validation, trace). `Patch` is the
  runtime's transport; `Operation` types moved to `reactifact.operations`.
- **HITL (§60)**: `effects.ask(...)` → `PendingQuestion`, answered with
  `effects.resume(...)`; `InterruptPatch` removed.
- **Recipes `reactifact.recipes`**: `fan_out_sources`, `materialize_doc`,
  `StatusMachine`, `keyword_score`/`stem_words` (EN/RU), change→rebuild
  rollback helpers.
- **Branching & merge (§39-§40)**: `Context.branch()`, three-way `merge()`
  with explicit `MergeConflict`, `BranchStore` over KV, CLI.
- **Replay (§55)**: `ReplayLLM` record/replay, deterministic state replay.
- **Evaluation harness (§56)**: `reactifact.eval` — multi-level metrics over the
  final state.
- **Adaptive scheduling (§26, §24)**: `Runtime(scheduler=…)` —
  filter (rules) → deterministic rank → LLM tie-break (app-owned system
  prompt) → optional top-k; HITL-resume is always pinned; `Agent.capabilities`.
- **Structured I/O**: `structured_llm`, `StructuredLLM`, `llm_reply`,
  `PromptTemplate`/`MessagesPrompt`, typed `Message` roles + factories.
- **Auto-derived `artifact_type`** from `Produce[Foo]`.
- **Observability (§54)**: SQLite trace store, dashboard with sequence and
  evidence-graph (Mermaid), Langfuse/Postgres sinks.
- **Viz & CLI**: `blueprint`/`context_to_mermaid`/`trace_to_mermaid` and
  `python -m reactifact {graph,context,trace,replay,branch}`.
- **Providers**: OpenAI-compatible chat/embedder + Anthropic, Gemini, Mistral,
  OpenRouter, Groq, xAI, DeepSeek, Azure, and more; image/speech/video; fakes.
- **`reactifact` console script** (`uv add` → `reactifact graph …`).

### Added — examples (in-repo, not shipped)

`knowledge` · `research` · `medic-lab` · `devops` · `repair` (Russian by
design, with plan/estimate UI + CSV export) · `forklab` (branch/merge) ·
`llm_ladder` (learning path) · canonical-pattern ports: `reflection`,
`map_reduce`, `supervisor`, `summarize`, `time_travel`, `adaptive`.

### Changed

- `Produce` no longer returns `Patch`; effects are the authoring surface.
- `Agent.execute` runs produces; the runtime compiles the effects slot.
- `MergeConflict`, `ReplayLLM`, `reactifact.eval`, scheduler — new core surface.

### Removed

- `InterruptPatch`, `Patch.merge_existing_patch`, `Patch.to_dict`, `examples/plan`.

### Notes

- Requires Python ≥ 3.11; only `pydantic>=2.13` is mandatory at runtime.
- `uv build` ships only the `reactifact` package (examples/tests stay in-repo).
