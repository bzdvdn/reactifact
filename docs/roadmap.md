# Roadmap

reactifact is pre-1.0 with one maintainer. This page is the honest current state
of “what’s next” — not a wishlist. Released changes live in
[CHANGELOG.md](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

_Last reviewed: 2026-12-26 (0.46 line + review follow-ups)._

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

- **0.46 — extraction receipts and calibration.** 0.44 shipped the tool
  catalog and lazy loading; 0.45 shipped streaming native tool calls and the
  class-first `ToolLoop`; 0.46 (unreleased) shipped provider parity, typed loop
  events, `ObservationStore`, trace-to-test, MCP lifecycle, `ToolPolicy`, the
  PostgreSQL `reactifact` schema default, join ambiguity guards
  (`AmbiguousJoinError`/`LatestBy`) and the full capture/calibration boundary
  without claiming semantic truth:
  - `SourceCapture`/`ExtractorIdentity`/`ResolvedSource` and capture at
    `Source.resolve_captured()`, `add_materialize_doc(capture=True)` and
    `knowledge` ingestion (`KnowledgePipeline(capture=True, capture_store=...)`);
  - `CaptureStore` raw-byte archive (`InMemoryCaptureStore`/`FileCaptureStore`)
    and `add_materialize_doc(capture_store=...)` (`raw_archived`);
  - `Document.metadata["capture"]`, archive/chunk/ref propagation and
    failed-capture records on `IngestFailure`;
  - honest verification: `verify_capture_bytes` and `verify_extraction` →
    `match` / `drift` / `unverifiable` (deterministic re-run only, never truth);
  - optional `Attestation` records + verifier hook, duplicate-key/identity
    warnings for aliased attestors, `output_sha256` + kind-aware
    `duplicate_attestation_outputs` and receipt collision flags (no crypto
    dependency in core; a signal, not proof of independence);
  - replay-state guard for same-Context retries: `verify_replay_state` /
    `ReplayStateMismatch` / `ReplayDrift` with missing/changed/added candidate
    diff, explicit `allow_drift=True` requiring a reason/actor, and
    `record_replay_provenance` / `AuditReport.replays` distinguishing a true
    replay from a drift-accepted fresh run;
  - `AuditReport.hash_algorithm` / `hash_canonicalization` / `hash_scope` and
    `code_version_dirty` schema fields (and Markdown rendering),
    `register_canonicalizer(tag, fn)` + golden `canonical-json-v1` fixture, plus
    the support example's `Reply.approval_state`
    (`approved`/`rejected`/`stale`/`expired`/`legacy`/`unverifiable`),
    frozen `reactifact.legacy.canonical_json_v1` vector + recorded
    `approval_hash_canonicalization`, `refund:{order_id}` business key and
    literal formatter-token/exact-multiset reply validation;
  - `FixtureManifest` / `CalibrationReport` / `calibrate_extractor` in
    `reactifact.testing`: frozen manifest hash, separate fixture authorship,
    `n`/seeds/false-negative/false-positive rates and status, explicitly a
    measurement rather than a per-run certificate (selection bias remains out
    of scope);
  - typed artifact expectations (`Expectation`, `ExpectationOp`,
    `ExpectationAction`, `ExpectationManifest`, `ExpectationResult`,
    `ExpectationViolation`): attached to nodes, checked before commit, BLOCK
    fails loudly and FLAG records a deviation artifact/trace decision, with
    the content-addressed manifest seeded into Context and surfaced in
    `AuditReport`;
  - server-side MCP tracing (`MCPTraceConfig`/`MCPTraceContext`/`McpToolCall`/
    `mcp_columns`: one standalone `RunTrace` per `tools/call` with per-call
    scope/session/metadata, redaction/limits and optional error classifier) and
    multiple trace dashboards over one store (`dashboard_id=` namespaces UI
    preferences, distinct prefixes/scopes/columns).
- **0.47+ additive line.** Next focus is optional token-aware context
  budgeting/compaction, bridging `ToolPolicy` approval decisions into HITL
  flows, shared storage/pool lifecycle, catalog/concurrency polish,
  trace-to-test ergonomics, provider/attestation verifier adapters and further
  trace UX. Durable execution and a distributed runner stay deferred (post-1.0
  or a separate optional package). After 0.46's two documented breaking
  changes, the aim is additive work before 1.0; any unavoidable breaking
  change gets a migration guide and CHANGELOG entry.
- **Receipt/replay/effect hardening follow-ups (0.47+, from review).**
  - Dirty-tree-aware default `code_version`/`code_version_dirty` population
    (`git describe --dirty` or per-node function hashes); explicit
    `REACTIFACT_CODE_VERSION` / `REACTIFACT_CODE_VERSION_DIRTY` remains the
    deployment contract.
  - Fixture protocol hardening: witnessed `frozen_at`/published manifest
    reference before outputs, falsifiable scope strings and explicitly separate
    extractor authorship (the manifest already records fixture authorship and
    hashes; representativeness stays unclaimed).
  - Proactive HITL stale state: when a `Decision` hash changes while its
    approval `PendingQuestion` is pending, mark/surface the question as `stale`
    before `finalize` (trace/UI), keeping `stale`/`expired`/`rejected` distinct
    instead of only reporting the mismatch when the answer is applied.
  - Expectation extensions: cross-artifact/aggregate predicates (for example
    per-message grades vs an aggregate verdict), policy composition with
    `Verify`/`Guardrail`, versioned expectation registry and dashboard/UI.
  - Expectation consumer safety: a static `flow.validate()`/lint nudge for a
    node that consumes an artifact type with an upstream `FLAG` expectation
    without declaring that it observes/acknowledges (or explicitly waives)
    `ExpectationResult`; start as a warning with an explicit opt-out rather
    than implicit gating. Waivers are explicit records (`expectation_id`,
    consumer, `reason`/`actor`, `expires_at` or explicit indefinite) visible in
    `flow.describe()`, validation reports and trace, not source-only; an
    expired waiver re-enables the check with the same gate severity and a
    distinct diagnostic (`waiver_expired` vs `unwaived`), and renewals create
    a new record rather than mutating the old one. Rollout is per-expectation
    (`warning` → `error`, optional `warn_until` auto-promotion or
    policy-required promote/renew), and policy may require a distinct approver
    after a self-renewal threshold with its own rejection code. Separately, an
    explicit `QUARANTINE`/taint action or artifact marker with opt-in
    propagation/compensation for committed outputs and their consumers — never
    retroactive undo; `FLAG` remains observational by default.
  - Approval reason codes: if alerts need finer granularity than
    `ApprovalState`, add an additive typed `reason_code`/`ApprovalReasonCode`
    beside the human message for `UNVERIFIABLE` cases (for example
    `unsupported_canonicalization`, `missing_hash`) in 0.47+; 0.46 keeps the
    stable `UNVERIFIABLE` state and manual-review path. Keep the literals in
    one registry/list, test that every `UNVERIFIABLE` record carries a
    non-empty token from it beside the human sentence, freeze the serialized
    snake_case spelling, and retain a fixture written with the old literal so
    alert keys keep matching when the enum lands.
  - Legacy canonicalization golden fixtures: widen the frozen
    `canonical-json-v1` vectors with a non-ASCII description, an absent optional
    field and an unknown/extra field, pinning canonical bytes literally (not
    re-derived from the canonicalizer under test) so a lossy round-trip or
    parser drift fails on a fixture rather than on a production record.
  - Replay drift acceptance vocabulary and registry: keep free-text `reason` +
    `actor`, add optional namespaced `reason_code` (`core.*` /
    `app.<name>.*`) with write-strict/read-tolerant validation (typos rejected
    at write time; unknown or future codes preserved and surfaced as
    `unclassified`), deprecated entries (`deprecated_since`/`replaced_by`)
    kept through the audit retention window and rejected for new writes, and
    an exportable registry snapshot alongside receipts when an app is
    decommissioned. No hard closed core enum; the registry only governs the
    queryable code.
  - Claim-to-test mapping: list the test names that back each documented claim
    next to the claim so review can check the sentence against the suite.
  - Business-key effect-ledger helpers: explicit model — immutable intent row
    per `order_id` (partial unique index on `order_id` where `kind='refund'`)
    with attempts in a separate log, or attempts sharing the table with
    `failed` excluded by predicate and a documented retry transition; uniquely
    belongs to the intent, never failed attempts. Lookup by order id (not key
    string); intent row written before the external call, reconciler settling
    pending rows by order id, concurrent worker tests, and a
    one-retention-window alias/read-by-order-id migration path for pre-release
    keys. Always lock `order_id` before reading ledger rows, use a short
    lock timeout (e.g. 3s) with a retryable error, and never auto-retry a refund
    create without the caller's idempotency key. During migration make the
    reconciler deterministic (prefer the succeeded row, assert amount/currency
    agree, otherwise flag for review). Idempotency retention is
    `max(longest retry window, longest approval window) + margin`, separate from
    trace retention; use the DB `now()` for the window (record it beside app
    time if app-side skew grace is kept), have the pruner refuse keys
    referenced by a pending decision or open reconciler row, and make the
    dry-run report include the count, kept/refused reasons, a digest of the
    would-delete set (including cutoff and DB `now()`) and a per-run deletion
    cap of `min(absolute_limit, percentage_of_current_table)`.
- **Warehouse/table snapshot capture (0.47+).** SQL/warehouse Sources should pin
  data snapshots, not only artifact versions: a `TableSnapshot`/`WarehouseSource`
  capture with warehouse/table/partition, `snapshot_id`/`as_of`/`query_id`, a
  canonical engine-agnostic `query_sha256` (SQL + bound params), `result_sha256`,
  row count, environment metadata (engine/schema/column version, collation/
  timezone/planner settings), plus an optional raw-result archive in
  `CaptureStore` when the warehouse has no immutable snapshot. Pin the exact
  extract the node consumed (table name is only a locator): inline small
  extracts or content-address them in `CaptureStore`, with `result_sha256`
  alongside query hash/parameters. Verification must report `drift`/
  `unverifiable` when a restated live table no longer matches the pinned
  snapshot; direct tool/DB reads without capture stay `partial` and must not
  claim snapshot pinning.
  - **As-read vs as-now is the design principle.** A capture is a time-slice,
    not a timeless pin: the difference between the recorded “as read” result and
    a current “as now” re-read is the measurement of restatement. Replay against
    a restated source must never report `clean`; `clean` would require
    restatement to be impossible, which cannot be verified from inside.
  - **Keep semantic, content, temporal and environment identity separate.**
    `query_sha256` covers the canonical query + bound params + explicit
    extraction contract and is engine-agnostic; `result_sha256` covers exact
    result bytes; temporal identity is `snapshot_id`/`as_of`; engine/schema/
    column version, collation/timezone and planner settings are attestable
    environment metadata, never folded into the semantic query hash. Hashing
    temporal identity into a separate `capture_sha256` over that identity tuple
    (`query_sha256`, `result_sha256`, `snapshot_id`/`as_of`, extractor
    identity) — alongside `result_sha256` as the content-only hash used for
    comparison and content-addressed dedup — prevents a
    corrected-then-reverted table (identical bytes at a different time) from
    collapsing two receipts into one; verification can report “content matches,
    temporal identity differs” without erasing restatement evidence. Prefer
    source-authoritative `snapshot_id`/revision/commit over a client-only
    timestamp.
  - **Engine upgrades are a verdict, not an audit amnesty.** Compare semantics
    first (“same extraction?”), then content/temporal identity, then
    environment metadata; a bumped engine/schema yields a distinct reportable
    verdict (`same_extraction_newer_engine` / `environment_drift`) rather than
    making every prior receipt unverifiable-by-construction or silently passing
    as identical. If engine semantics actually changed, the result may be
    non-comparable, but the receipt states why.
  - **Identity is not reproducibility.** Document at the top of the receipt
    schema: `query_sha256` and bound parameters identify the extraction, they
    do not reproduce it; only a pinned snapshot or archived result bytes
    reproduce it. The reproducibility claim pins semantics (canonical query +
    params + snapshot), not the engine version string.
- **Source/connector breadth.** More `Source`/`Connector` implementations are
  planned, not shipped yet — direct API, keyword and SQL sources should be added
  when real examples need them, without changing the small `Source` protocol.
- **1.0 API freeze.** Commit to SemVer 1.x with three tiers:
  - **Core** (frozen hardest): `Context`, `Artifact`, `Flow`, `FlowStage`,
    `Stage`, `NodeHandle`, `Port`, `Effects`, `Patch`, `Application`,
    `RuntimeResources`, `Source`, `Tool`, `Injected`/`Unscoped`, `Patch`
    operations, provenance, HITL/outbox, `RunConfig`/`Budget`. Config surface
    on core objects (`context_builder`, `verification_threshold`) is core too.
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
