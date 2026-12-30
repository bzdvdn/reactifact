# Release management

How a `reactifact` version is cut, built, verified, and published.

## Versioning

- [SemVer](https://semver.org/); pre-releases carry an `rc` mark (e.g.
  `0.20.0rc1`), dropped for the stable cut (`0.20.0`).
- The version lives in **one place**: `pyproject.toml` → `[project] version`.
  `reactifact.__version__` reads the installed distribution metadata;
  `tests/test_version.py` guards the match.

## Changelog rule

Every user-visible change lands in `CHANGELOG.md` (Keep a Changelog). Cut the
entry when the version is bumped:

1. move unreleased items under a new `## [X.Y.Z] — <date>` heading;
2. group them as `Added` / `Changed` / `Removed` (deprecations too);
3. put every breaking change under a `### Breaking` heading, even in `rc`s.

## Upgrading

0.46.0 has a [migration guide](migration-0.46.md); 0.40.0 has a [migration guide](migration-0.40.md); 0.38.0 has [its own](migration-0.38.md); 0.35.0 has [its own](migration-0.35.md); 0.33.0 has [its own](migration-0.33.md); 0.31.0 has [its own](migration-0.31.md); 0.30.0 has [its own](migration-0.30.md); 0.25.0 has [its own](migration-0.25.md); 0.24.0 has [its own](migration-0.24.md); 0.23.0 has [its own](migration-0.23.md); 0.20.0 has [its own](migration-0.20.md). `CHANGELOG.md`
remains the source of truth for what changed between versions, and breaking
entries are marked per the rule above. A few changes worth knowing if you're
crossing them (see also [migrating.md](migrating.md) for porting from other
frameworks):

- **0.47.0** — additive operational line: `ToolPolicy` → HITL bridge
  (`approve` → approval question, `deny` → blocked observation, `allow` →
  execution, every evaluation traced); contracts schema v2 with `review_view`
  and historical `as_of`/`review_within` views; explicit quarantine
  dispositions, owner propagation, bounded retention and the trace-store
  Quarantine review queue (`/hitl?tab=quarantine`, `/api/quarantine`,
  `reactifact quarantine`); business-key `EffectLedger`/`PostgresEffectLedger`
  migrations and `LedgerOutboxDispatcher`; warehouse `TableSnapshot` capture;
  token-aware context/history compaction (`add_token_budget_compactor`,
  `TokenBudgetHistoryCompactor`, `ChatMemory(max_tokens=...)`,
  `ObservationStoreCompactor(max_tokens=...)`); shared `PostgresPool` and
  real-PG conformance; trace-to-test ergonomics (seed filters/redaction,
  `written_types`, golden verify, CLI flags); HMAC/HTTP attestation verifiers;
  `JSONSource`/`SQLiteSource` and live SQLite/PostgreSQL warehouse adapters;
  `ToolPacing` rate limits/circuit breakers; provider-aware token counters
  (`reactifact.token_counters`); live SSE trace updates, multi-run compare and
  list grouping; `flow.chain`/`flow.fanout` (`FlowStage.chain`/`fanout`)
  typed wiring sugar;
  trace/contracts P0 polish and `create_observability_router` composition.
  Additive: no breaking changes.
- **0.46.0** — provider parity and tooling hardening: Anthropic/Gemini native
  tool calling, reasoning/thinking separated as `LLMResponse.reasoning`/
  `LLMCall.reasoning`, Anthropic forced-tool and Gemini `responseSchema`
  structured output; typed `ToolLoop` events (`ToolLoopEvent`, `ReasoningDelta`,
  per-run `on_event=`/`iter_events`, `ToolUse(on_typed_event=...)`);
  `ObservationStore` recipe; `TraceScenario`/`scenario_from_trace` trace-to-test
  plus `reactifact scenario --from-trace`; MCP `MCPClient` lifecycle
  (prefix/refresh/attach/resources/prompts), server-side MCP tracing
  (`MCPTraceConfig`/`McpToolCall`, one standalone trace per tool call) and
  `tool_policy=` (`DefaultToolPolicy`, `ToolPolicyDecision`, audit decisions);
  multiple trace dashboards over one store with `dashboard_id=`-isolated UI
  preferences. It also adds
  extraction receipts and calibration (`SourceCapture`/`CaptureStore`,
  `verify_extraction`, `Attestation`, `FixtureManifest`/`calibrate_extractor`),
  join ambiguity guards (`AmbiguousJoinError`/`LatestBy`/replay provenance),
  audit hash scope/canonicalization/dirty-version fields, typed pre-committed
  node expectations (`Expectation`/`ExpectationManifest`, enum ops/actions,
  BLOCK/FLAG and receipt surfaces), the shared `ApprovalState` lifecycle enum
  and a hardened support example (business-key idempotency, decision-bound
  HITL, strict numeric reply validation, pre-committed expectations and an
  audit receipt exposed by CLI and `/api/support/receipt/{session_id}`). PostgreSQL stores now default to the
  `reactifact` schema with a
  legacy-table guard. Breaking: `ToolLoop.on_event` takes typed events, and
  existing Postgres tables in `public` need `schema="public"` or moving to
  `reactifact` — see the [0.46 migration guide](migration-0.46.md).

- **0.45.0** — streaming native tool calls (`LLMResponseChunk.tool_calls`,
  `OpenAICompatProvider.stream`, `native_stream`/accumulators, streamed
  tool-call tracing) and the class-first `ToolLoop` core loop in
  `reactifact/tools/loop/` (exported from `reactifact.tools`) with overridable
  hook methods (`on_event`, `on_tool_result`, `guard_tool`,
  `compact_history`, ...). `run_tool_loop(...)` remains in
  `reactifact.recipes` as a deprecated compatibility wrapper with a
  `DeprecationWarning`. No immediate removal; breaking removal comes after the
  migration window.

- **0.44.1** — token/cost budget overshoot now commits the completed
  generation and records its spans/LLM calls in the trace instead of dropping
  them; the outcome decision includes usage and limit details. No breaking
  changes.

- **0.44.0** — tool catalog and selective lazy loading (`ToolCatalog`,
  `load_tools(group_id, tool_names=...)`), `search_tools`/`invoke_tool` with
  resolver/ranker/formatter hooks and target-named observations/trace, tool
  metadata fields, dependency-free JSON Schema validation with `BAD_ARGS`, and
  per-round `tool_selector`/`ToolFilter` in `run_tool_loop`/`ToolUse`. No
  breaking changes.

- **0.43.0** — model-facing tool compaction (`ToolOutput.llm_text`/`llm_data`,
  `compact_for_model`, per-tool observation caps), observation folding and
  trace events in `run_tool_loop`, per-tool visibility/concurrency metadata,
  deferred tool groups in `run_tool_loop`/native `ToolUse`, `Transcript.history`,
  plus trace analytics filters/rollups, artifact history and run comparison
  API/UI, lighter session timelines and bulk delete/export. No breaking changes.

- **0.42.2** — run-scoped HITL card on the trace page and lean event-scoped
  span/commit reads, so a single run no longer shows or stores every historical
  `PendingQuestion` it read. No breaking changes.

- **0.42.1** — trace-table columns: tombstone/empty-write safety, multi-agent
  filters, `event_artifact=True`, HITL `related_run` follows
  (`resumed_question` / `answered_question`) and timeline-backed
  `chat_columns()` presets. No breaking changes.

- **0.42.0** — HITL hardening and traceability: explicit run links for
  `PendingQuestion` asks/answers, the `hitl_questions` ledger, HITL inbox and
  answer-above-ask grouped runs, plus the optional sandbox boundary and reusable
  knowledge index contract suite. No breaking changes.

- **0.41.0** — typed `Flow` graphs and stages replace the legacy
  `Group`/`Step`/`Pipeline` authoring layer, together with storage/durability,
  provider and contract/trace hardening.

- **0.40.0** — API consolidation and the last planned breaking release. The
  compatibility aliases `Agent`, `ToolUseAgent`, `HITLToolAgent`,
  `normalize_agents`, `pipeline_agents`, `FromKey`, `Pipeline.add`,
  `Daemon.runner`, `Step.read_specs` and
  `Artifact.at/history/diff/get_all_versions` are removed, together with the
  `reactifact.agent` package and the `agents=`/`schedule()` aliases. See the
  [0.40 migration guide](migration-0.40.md).

- **0.38.0** — the chat wire gained a `tool` frame (tool calls moved off the
  internal `agent` kind), `create_chat_router` enables keep-alive `: ping`
  comments and an `error` frame by default, and `ChatEventKind` is a string
  enum. See the [0.38 migration guide](migration-0.38.md) for the client-side
  checklist and the opt-outs.

- **0.35.0** — breaking authoring cleanup: `Step.on`/`Pipeline.agent(...)` are
  gone, `Group(on=...)`/`StepReaction` own the wake contract, `Select.when`
  receives an `Artifact`, and contracts use `groups=` by default. See the
  [0.35 migration guide](migration-0.35.md); templates and provider setup use
  `LLMSpec`/`EmbeddingSpec`.

- **0.34.0** — additive authoring/DX release: `Select.by_fields`,
  `Select[T].idempotent` reactions, `ToolUseAgent(follow_steps=...)`,
  public resource-factory types, typed `TurnContext` assistant, and
  workspace-scoped applications/traces. No migration guide; no breaking
  changes.
- **0.33.1** — packaging-only patch: include the traces favicon in the
  wheel so `/traces/assets/favicon.svg` works in an installed distribution.

- **0.33.0** — authoring-model cleanup: `Agent` is the single group and
  requires `consumes`; `Step.on` (with `Select[T]`/`Join`) is the step reaction,
  typed parameters are reads, and `Step[T]`/`Latest[T]` are gone.
  `Select`/`SelectSpec` replace the old `Read` surface,
  `ScenarioLab` takes an `Application`, and `ToolUseAgent`/`HITLToolAgent` are
  the canonical tool-loop names. See the
  [0.33 migration guide](migration-0.33.md).

- **0.32.0** — typed keyed DI (`ResourceKey` + `FromKey`), required-service
  failures, staged event draining and `post_turn`, `TurnContextStep` id/cleanup,
  resource-aware validation with staged diagnostics, and provider-only
  `native_complete`. Memory callbacks now receive `RuntimeResources`. See the
  [0.32 migration guide](migration-0.32.md).

- **0.31.0** — additive authoring upgrades: `Read.describe()`/`ReadSpec` and
  declarative `Condition` trees, enum case keys in `Pipeline.branch`, stable
  `ToolAnswer` ids and `on_event` on `ToolUse`, `TurnContext` additions,
  `CleanupPlan`, and `Chat.session()` returning a read-only `SessionView`.
  Contracts now expose `reads` and readable condition text. See the
  [0.31 migration guide](migration-0.31.md).

- **0.30.0** — the `Agent`/`Step` split is complete: steps own `reads`, agents
  are pure work, `Agent` owns `consumes`, `StepGroup`/`create_step_group`/
  `groups=` are gone, `Pipeline` is the authoring object and definition, and
  `Application(pipeline)` is the runnable app; `RunConfig` owns runtime settings
  and resources (including a `ResourceContext` factory), and `app.daemon()` is
  the scheduler path. `Chat` accepts a `Pipeline` or `Application`; `Runtime`
  is low-level and imported from `reactifact.runtime`. See the [0.30 migration guide](migration-0.30.md).

- **0.25.0** — mostly additive ergonomics: `scope=` on `Step`/`@step`,
  cross-turn `Unscoped()`, the `TurnContext` recipe, side-effect-only steps,
  typed `CurrentRequest`, `Step.progress`, `[tool.reactifact]` config, and
  `skills install --target opencode|all|auto`. Two planned removals break
  compatibility: `EmbeddingSource` (use the knowledge layer + `IndexSource`)
  and the 0.20 tool-module shims (use `reactifact.tools.*`). See the
  [0.25 migration guide](migration-0.25.md).
- **0.24.0** — CLI/daemon/MCP/HTTP adapter work, `check`, `new agent`,
  `demo --web`, pipeline tools and HITL/approval recipes. The LLM helpers
  (`structured_llm`, `json_schema_llm`, `llm_reply`, `chat_complete*`,
  `StructuredLLM.call`) now take an `LLMProvider` (or `None`), not a `Context`.
  `Agent`, `create_agent`, `validate_agents`, `agents=` and the
  `reactifact.agents` module are removed; use `StepGroup`, `create_step_group`,
  `validate_contracts(groups=...)` and `groups=`.
- **0.23.0** — the typed `Chat` facade (`answer/traces/lifespan/test_client`),
  `Inject`/`Depends` tool DI, typed tool results and structured tool errors,
  function-first `PlanExecute`/`ReflectionLoop`, tail trace sampling and
  retention. `Produce`/`@produce`/`ProduceCall`, `also_creates=`/`reacts_to=`
  and `Effects.ask/resume/act` are removed (the last has no prior deprecation
  release; use `Human`/`Outbox`); the remaining deprecated bridges are
  documented in the 0.23 migration guide.
- **0.22.0** — CLI scaffolding (`new app|daemon`, `doctor`) and bundled
  FastAPI/daemon templates (FastAPI remains an optional core extra);
  provenance-aware `MemoryStore` with post-commit indexing; per-request chat
  resources; typed run events, checkpoints/forks, retries/timeouts, tool
  record/replay, swarm/map_reduce, optimistic concurrency/merge policies, typed
  HITL answers and trace scopes. `Produce`/`ProduceCall`/`@produce` leave the
  top-level `__all__` and are removed in 0.23.0.
- **0.21.0** — the optional, code-first `reactifact.knowledge` layer:
  `Connector → RawDocument → Document → Chunk → Index`, incremental `DocStore`
  state, `FilesystemConnector`, hybrid BM25 + RRF retrieval, `MemoryIndex` /
  `SqliteIndex` / `QdrantIndex` / `ChromaIndex` / `PgVectorIndex`, a domain
  `rerank=` hook plus `llm_reranker`, and an optional knowledge status router.
  `IndexSource` / `IngestStep` are the explicit bridges into `Source` / `Step`;
  core has no new runtime dependency.
- **0.20.0** — the new core line. `Step`/`@step` replace the `Produce` authoring
  surface; class steps take `effects: Effects` (`self.effects` is gone);
  `Artifact` is a frozen handle over a content-addressed version store; sessions
  use the v2 `blobs`/`data_ref` format; and the legacy example set was removed.
  `Produce`, `ProduceCall`, `@produce`, `StepGroup.produces`, `Artifact.at/history/
  diff` and the top-level tool-module shims remain importable for the 0.21
  compatibility window; `Produce`/`ProduceCall`/`@produce` are no longer part of
  the top-level `__all__`; `Produce`/`ProduceCall`/`@produce` are removed in 0.23.0, while the other bridges are kept through 0.24.0.
- **0.14.0** — behavior-visible (non-breaking) changes to know about:
  - `Budget.max_seconds` is now a **hard** turn deadline: the runtime cancels
    the generation in flight when it passes (a hung LLM call is actually
    stopped) and ends the turn with `RunOutcome.BUDGET_TIME_EXCEEDED`; the
    cancelled generation's trigger batch is left queued for a resume. Before,
    the check only ran between generations, so a run could overshoot it.
  - A new `RunOutcome.STOPPED` is reported when `Runtime.request_stop()` /
    `ashutdown()` ends a run at a generation boundary.
  - Logging is silent by default — nothing is emitted under `reactifact.*`
    until `configure_logging()` is called.
- **0.11.0** — behavior-visible (non-breaking) changes to know about:
  - `RunTrace.duration_ms` is now **milliseconds** (it carried raw
    `time.monotonic()` seconds before, so the dashboard showed `0 ms` and the
    Langfuse run span ended ~1000× too early). `RunStats.duration` stays
    seconds.
  - `RunTrace.started_at` is now the turn **start** (previously the end), and
    `AgentSpan.started_at` is persisted (SQLite/Postgres auto-migrate) to power
    the dashboard timeline.
  - The `TraceReader` protocol grew a `sessions()` read; the dashboard's
    `create_trace_router` now expects a `TraceStoreProtocol` (read + the tag
    annotation methods). The built-in `TraceStore`/`PostgresStore` satisfy it;
    a custom reader implementing only `query`/`get` needs `sessions()` and the
    annotation methods for the new pages to work.
- **0.10.0** — behavior-visible (non-breaking) changes to know about:
  - `PromptTemplate.render` now substitutes only *identifier-shaped* `{field}`
    placeholders and leaves other braces verbatim, so a literal JSON example in
    a prompt needs no `{{`/`}}` escaping. A placeholder *inside* a JSON object
    still needs the object's outer braces doubled (`{{"answer": "{answer}"}}`).
    Templates that relied on `str.format` treating a stray `{...}` as an
    error/format-spec now pass it through.
  - `reactifact.chat.ChatEvent.kind` is a closed
    `Literal["session","status","message"]`; constructing one with an arbitrary
    `kind` now fails validation.
  - Provider/`WebSource`/OTLP/Langfuse HTTP clients are created lazily per event
    loop (no more `RuntimeError: Event loop is closed` across loops); an
    injected `client=` is still used as-is.
  - `Runtime.arun/astream` gained a keyword-only `request=`; `Runtime.run`/
    `run_once` likewise. Existing positional calls are unaffected.
- **0.7.0** — `Context.merge_from` now preserves the `id` of an artifact
  that exists in `other` but not in `target` (it previously minted a fresh
  one). If you relied on the old id-regenerating behavior — unlikely, since
  it silently detached the merged artifact from any relation pointing at
  its original id — pass the artifact through `create(data, id=new_id())`
  yourself before merging to keep the old effect.
- **0.2.0** — `reactifact/__init__.py` re-exports only the core surface
  (~40 names, down from ~150); eval, tracing, checkpoint/branch backends,
  the chat/web layer, the adaptive scheduler, replay, structured-LLM
  helpers, viz, and prompt templates moved to their own submodule imports.
  Nothing renamed — see the `### Breaking` entry in `CHANGELOG.md` for the
  full before/after import list.
- **0.4.0-rc1** — `LLMRequest.temperature` changed from a hard-coded `0.7` to
  `float | None`; `None` now means "omit → provider default" instead of "use
  `0.7`". Same call shape, different generation behavior, no error raised —
  pass `temperature=0.7` explicitly (per-call or on the provider) if your code
  relied on the old implicit default.
- **0.1.0-rc1** — `Produce` no longer returns a `Patch`; it writes
  `effects.create/update/link/ask/resume` and returns `None` (see
  [effects](effects.md)). `InterruptPatch`, `Patch.merge_existing_patch` and
  `Patch.to_dict` were removed.

## Release checklist

What must be true before cutting a release — and, specifically, the bar for
leaving pre-1.0 and shipping **1.0.0**:

- [ ] `uv run python -m pytest -q` is green, coverage ≥ the `fail_under` floor
      (and `reactifact/quota.py`, `metrics.py`, `eval/` not the tail).
- [ ] `uv run python -m mypy` and `uv run python -m ruff check` /
      `ruff format --check` are clean.
- [ ] `uv run --group docs mkdocs build --strict` is clean (CI enforces it).
- [ ] The public surface is unchanged except as the freeze test
      (`tests/test_public_api.py`) and `docs/en/api.md` §Stability record; any
      rename/removal has a `### Breaking` changelog entry and a deprecation
      window behind it.
- [ ] The wheel smoke job passes in a clean venv (`uv build`, import, CLI).
- [ ] Bundled template `reactifact>=` pins and generated-project smoke match this release.
- [ ] `CHANGELOG.md` moves `[Unreleased]` under `## [X.Y.Z] — <date>`.
- [ ] `tests/test_version.py` passes (distribution metadata matches
      `reactifact.__version__`).

**1.0 criteria** (all of the above, plus):

- [ ] Two consecutive minor releases with no `### Breaking` entry.
- [ ] Every documented submodule `__all__` — including optional knowledge,
      quick, masking, audit, redaction, viz, web, testing, MCP and A2A surfaces
      — is pinned by the freeze test and reflected in `docs/en/api.md`.
- [ ] The safety/eval/observability surfaces (guardrails, authz, quota, eval,
      online eval, metrics, tracing) each have usage docs and tests.
- [ ] No `rc`/`Unreleased`-only guarantees leak into the contract.

## The release loop

```bash
# 0) the version being cut (pyproject.toml and CHANGELOG agree on it)
VERSION=0.35.0

# 1) sanity
.venv/bin/python -m pytest
.venv/bin/python -m mypy
.venv/bin/python -m ruff check
.venv/bin/python -m ruff format --check
.venv/bin/lint-imports
uv lock --check

# 2) version + changelog (see above)

# 3) build artifacts (clean stale build/ + dist/ first; setuptools reuses build/lib)
rm -rf build dist *.egg-info
uv build                     # dist/reactifact-$VERSION-py3-none-any.whl + sdist

# 4) verify the wheel in a scratch venv (not the workspace, so no PYTHONPATH)
uv venv /tmp/reactifact-rc
uv pip install --python /tmp/reactifact-rc/bin/python --quiet dist/reactifact-$VERSION-py3-none-any.whl
/tmp/reactifact-rc/bin/python -c "import reactifact; print(reactifact.__version__)"
/tmp/reactifact-rc/bin/python -m reactifact graph examples.knowledge.agents 2>/dev/null \
    || /tmp/reactifact-rc/bin/reactifact --help >/dev/null   # console script present
# confirm the wheel contains reactifact + tracing templates and NOT examples/tests:
unzip -l dist/reactifact-$VERSION-py3-none-any.whl | grep -E "examples/|tests/|tracing/templates"

# 5) tag
git tag v$VERSION
git push origin v$VERSION

# 6) publish (PyPI token in env); publish only the new files, not an old dist/
uv publish --publish-url https://upload.pypi.org/legacy/ dist/reactifact-$VERSION*
```

## What ships

The wheel packages only the `reactifact` package (setuptools `packages.find`
excludes `examples`/`tests`) plus the trace dashboard assets
(`reactifact/tracing/templates/*.html`, `*.css`, `*.svg` and `*.js`). The sdist
also carries the
test suite for downstream packagers; examples and docs stay in the repository
and are the documentation-by-example.

## Rollback

A broken `rc` is fixed in the next `rc`/release — never rewrite history of a
tagged version. Keep patch releases strictly backwards-compatible (§61: the
framework is stable at the stated surface).