# API reference

`reactifact` has one authoring surface: the typed-port **`Flow`**. This page is
a map of the public layers; full signatures, types and docstrings are generated
from source in the [auto-generated reference](../reference/index.md) (including
[Recipes](../reference/recipes.md), [Knowledge](../reference/knowledge.md),
[Evaluation](../reference/eval.md), [Sources](../reference/sources.md),
[Providers](../reference/providers.md), [Tracing](../reference/tracing.md)).

## Stability

`tests/test_public_api.py` pins `reactifact.__all__` and the canonical
submodule exports (`reactifact.flow`, `reactifact.recipes`, `reactifact.chat`,
`reactifact.tools.use`, `reactifact.eval`, `reactifact.providers`,
`reactifact.tracing`, `reactifact.knowledge`, `reactifact.masking`,
`reactifact.audit`, `reactifact.redaction`, `reactifact.viz`,
`reactifact.web`, `reactifact.testing`, `reactifact.a2a`, `reactifact.mcp`,
`reactifact.replay`, `reactifact.verify`, `reactifact.metrics`,
`reactifact.guardrails`, `reactifact.authz`, `reactifact.quota`, …). Anything
not in `__all__` is an implementation detail. Breaking changes are recorded in
`CHANGELOG.md` under `### Breaking`.

## Authoring: `Flow`

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked, RunConfig, SUPPORTED_BY


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Artifact[Question]) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, question),),
    )


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
app = flow.compile(config=RunConfig(traces=True))
```

| Symbol | Role |
| --- | --- |
| `Flow(name="flow", *, allow_cycles=False)` | typed graph authoring object |
| `flow.stage(name="", *, reopen=False, wake="turn")` | open a named execution stage and return a `FlowStage` builder (`stage.node(...)`, `stage.output(...)`); recipes accept `Flow` or `FlowStage` |
| `flow.stages` | compiled runtime `Stage` values in declaration order |
| `flow.input(Model)` | declare an external typed input port |
| `flow.watch(Model)` | observe-only typed port |
| `flow.node(fn, *, name=, inputs=, provenance=, scope=, priority=, concurrency_limit=, capabilities=, retry=, timeout=, expectations=, aggregate_expectations=, on_expectation_violation=, quarantine_policy=)` | mount a sync/async typed callable; returns `NodeHandle` |
| `flow.chain(source, *steps)` / `stage.chain(source, *steps)` | linear typed wiring sugar: mounts callable steps (or uses pre-mounted `NodeHandle`s), binds each step's single compatible unbound parameter to the previous output, returns the last `NodeHandle`; ambiguous/missing matches raise `TypeError`; still normal reactive `created` wiring |
| `flow.fanout(source, *steps)` / `stage.fanout(source, *steps)` | mount several independent consumers of one source (callables or pre-mounted `NodeHandle`s), auto-binding each branch's single compatible unbound parameter; returns ordered `tuple[NodeHandle, ...]`; ambiguous/missing matches raise `TypeError` with rollback; normal reactive wiring |
| `NodeHandle` | `.created` / `.updated` / `.changed` / `.deleted` typed ports; `.case(Model)` for union results; `.in_(Model)` for `connect` |
| `Port[T]` | `.created`, `.updated`, `.changed`, `.deleted`; `.where(pred)`, `.debounce()`, `.readonly()`, `.subclasses()`, `.trigger` |
| `flow.any_of(*ports)` / `flow.join(*ports, key=..., debounce=..., on_duplicate=...)` | alternative fan-in / correlated all-of barrier; duplicate type rejected, ambiguous runtime matches raise `AmbiguousJoinError` unless `LatestBy(...)`/selector is explicit |
| `AmbiguousJoinError` / `JoinCandidate` / `LatestBy` | join ambiguity error (candidates, agent, event, run/generation, context hash, `to_dict()`) and explicit latest-by policy (`reactifact` / `reactifact.consume`) |
| `verify_replay_state` / `ReplayStateMismatch` / `ReplayDrift` | same-Context retry guard: hard-fails on `context_sha256` mismatch with missing/changed/added `JoinCandidate` drift; explicit `allow_drift=True` requires reason/actor and marks `fresh_after_drift`; optional namespaced `reason_code` via the write-strict/read-tolerant registry (`register_replay_reason_code`, `deprecate_replay_reason_code`, `classify_replay_reason_code`, `export_replay_reason_codes`) |
| `record_replay_provenance` / `ReplayRecord` | writes replay/drift result into the Context; surfaced by `AuditReport.replays` (JSON/Markdown) to distinguish true replay from drift-accepted fresh run |
| `Expectation` / `AggregateExpectation` / `ExpectationOp` / `AggregateOp` / `ExpectationAction` | pre-registered per-artifact and cross-artifact aggregate expectations attached via `flow.node(...)`; `artifact_type` accepts a model class or string, stores display name + canonical `artifact_type_id` (`type_id_of`) while legacy name-only strings keep 0.46 matching/digests; enums ops and BLOCK/FLAG/QUARANTINE; `ExpectationRegistry` pins versioned `(id, version)` definitions; `ExpectationGuardrail` composes with `GuardrailPolicy` |
| `ExpectationWaiver` / `flow.waive_expectation(...)` / `flow.expectation_waivers()` | append-only waivers (`reason`, `actor`, `expires_at` or `indefinite`) visible in `describe()`/validation/trace; expired waivers yield `waiver_expired`; per-expectation `severity`/`warn_until`/`owner` |
| `ExpectationStageAck` / `flow.acknowledge_stage_promotion(...)` / `flow.expectation_stage_acks()` | scoped acknowledgment of `expectation_stage_promoted` (config digest + `warn_until` bound, reason/actor, expiry or explicit indefinite); suppresses only the notice, not the effective gate; visible in `describe()`/validation |
| `ExpectationWaiverPolicy` / `WaiverPolicyViolation` / `waiver_renewal_statuses` | per-flow waiver renewal policy (`max_self_renewals`, `require_distinct_after`), `waiver_self_renewal_repeated` warning and `waiver_distinct_approver_required` rejection/error; streaks visible in `describe()`/`/contracts` |
| `QuarantineMarker` / `quarantine_markers` / `is_quarantined` / `QuarantineDispositionKind` / `QuarantineDisposition` / `QuarantineQueueStatus` / `quarantine_queue` / `quarantine_queue_entries` / `quarantine_dispositions` / `record_quarantine_disposition` / `record_quarantine_compensation` / `QuarantineRetentionPolicy` / `prune_quarantine` / `QuarantinePruneReport` | explicit quarantine marker for QUARANTINE failures (no retroactive undo; `owner` from `Expectation.owner`), opt-in `quarantine_policy="skip"|"propagate"`, disposition/claim queue (`acknowledged`/`compensated`/`released`/`expired`, StrEnums) and explicit compensation; review rows expose owner/status/age; deterministic admin retention clears aged payloads through `Context.erase` + `Tombstone`, keeping markers by default and refusing unresolved/protected/missing entries unless `unresolved="expire"` |
| `flow.connect(source, target)` | bind a source port to a node input port |
| `flow.output(port)` | mark a terminal port |
| `flow.groups` / `flow.pipeline` | cached compiled native groups / compiled definition snapshot (`turn_schedule` is `StagedSchedule` when stages are declared) |
| `flow.validate(...)` / `flow.wiring(...)` / `flow.describe()` / `flow.mermaid()` / `flow.artifacts()` | static contract/inspection |
| `CONTRACT_REPORT_SCHEMA_VERSION` / `review_view_from_payload` / `parse_as_of` / `parse_review_within` | contracts payload schema v2 requires `schema_version` + `review_view`; helpers validate legacy vs strict payloads and parse explicit `as_of`/review windows |
| `flow.compile(...)` / `flow.run(...)` / `flow.arun(...)` | build `Application` or run a fresh context |

Node callables accept typed artifact parameters (`T`, `Artifact[T]`, `list[T]`,
`list[Artifact[T]]`, `T | None`), injected resources, or `Context`. Return a
Pydantic model, `Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, `Outbox`,
a list/tuple of them, or `None`.

### Result primitives (`reactifact.flow`)

| Symbol | Role |
| --- | --- |
| `Artifact` | immutable `(id, version, data, content_hash)` handle |
| `Linked(value, links=((relation, target), ...))` | attach explicit provenance edges (`relation` accepts `RelationName`, `RelationSpec` or string) |
| `RelationName` / `RelationSpec` / `RelationRef` / `register_relation` / `is_known_relation` / `default_relations` | core provenance enum; registered custom relation spec (`description`, `include_in_audit`, `aliases`); typed authoring ref; validation and audit-default helpers; unregistered names warn in `flow.validate()` and surface as `unregistered_relation` trace decisions |
| `Updated(data, *, id, expected_version=None)` | optimistic update of an existing artifact |
| `Deleted(target, *, reason="")` | delete + emit a `Deletion` marker |
| `Deletion` | content-free marker artifact recording a normal delete |
| `Human[Answer](question, *, kind="general", notes=, id=)` | HITL `PendingQuestion` with schema from `Answer` |
| `Outbox(payload, *, kind=, idempotency_key, id=)` | enqueue a `PendingAction` for the dispatcher |
| `DeletionEvent[T]` | payload of a `.deleted` port |
| `Unscoped()` | `Annotated` marker to read matching artifacts across correlation scopes |

## Context and artifacts

| Symbol | Role |
| --- | --- |
| `Context` | versioned artifact state, provenance graph, resources; `get`, `latest`, `list_artifacts`, `related`, `why`, `sources`, `pending_questions`, `resume`, `pending_actions`, `mark_dispatched`, `mark_failed`, `mark_unknown`, `retry_action`, `resolve_action`, `announce`, `diff`, `checkout`, `branch`, `merge` |
| `RuntimeResources` | providers, sources, clients, authz, metrics, budgets; `register(Type, instance, owned=False)`, `get/require/has`, `from_env()`, `aclose()` |
| `ResourceContext` / `ResourcesFactory` / `ResourcesSpec` | types for `RunConfig.resources` values |
| `ResourceKey[T]` | typed key for duplicate resources; `Annotated[T, KEY]` |
| `ArtifactKey` | stable id scheme `ArtifactKey(Model, prefix="answer", field="query_id")` |
| `CurrentRequest` / `current_request()` | active `Runtime.arun(request=...)` mapping |
| `ArtifactConflict` | optimistic concurrency failure |
| `ContextCheckpoint` / `Commit` / `Read` / `Write` | history/commit bookkeeping |
| `Patch` / `Create` / `Update` / `Delete` / `Link` / `Unlink` | low-level compiled change-set and ops |
| `Effects` / `Handle` | low-level batched/conditional write slot inside a node |
| `Deleted` / `Updated` / `Human` / `Outbox` / `Deletion` | typed node results (also top-level exports) |
| `Progress` / `ProgressEvent` | ephemeral UI status via `context.announce` |
| `PendingQuestion` / `PendingAction` / `QuestionKind` | HITL and outbox artifacts; `PendingAction.status` is `pending`/`dispatched`/`failed`/`unknown` and `PendingAction.receipt` retains an optional provider receipt |
| `DispatchOutcome` / `DispatchFailedError` / `DispatchUnknownError` | dispatcher outcome contract: return `None` or `DispatchOutcome.delivered(...)`, `DispatchOutcome.failed(...)` for a proven non-effect, `DispatchOutcome.unknown(...)` for an uncertain external outcome; unclassified exceptions become `unknown`; reconcile with `Context.resolve_action(...)` |
| `validate_answer` / `AnswerValidationError` | validate a HITL answer against `resolution_schema` (`errors`) before resume |
| `Budget` / `RunOutcome` / `RunStats` / `RetryPolicy` | run limits, outcomes, retries |

## Application, chat and config

| Symbol | Role |
| --- | --- |
| `Application` | runnable app from `flow.compile(...)`; `run/arun/astream`, `run_context`, `answer`, `chat`, `http`, `router`, `daemon`, `as_tool`, `test_client`, `override`, `validate`, `describe`, `mermaid` |
| `RunConfig` | `resources`, `budget`, `tracer`, `traces`, `trace_sample`, `max_concurrency`, `isolate_errors`, `on_agent_error`, `lifespan`, `drain_unmatched_events`, `post_turn` |
| `RunResult` | `.context`, `.runs`, `.outcome`, `.latest(Type)`, `.sources(artifact)`, `.hash`, `.trace_id`, `.trace()` |
| `Chat` | session chat facade over `Flow`/`Application`: `invoke`, `stream`, `respond`, `respond_stream`, `history`, `answer`, `session`, `router`, `http`, `test_client`, `resume_pending` |
| `ChatMemory` (`reactifact.chat`) | bounded memory (`keep`, `summarize`+`summary_type`, `compact_commits`, `message_type(s)`) |
| `SessionStore` / KV backends | durable sessions over file/SQLite/Postgres |
| `Invocation` / `Turn` | retry-safe request identity and chat turn wrapper |
| `Daemon` | interval runner from `app.daemon(...)` |

## Recipes (`reactifact.recipes`)

Builders mount onto a `Flow` and return typed port(s)/handle(s). See
[Recipes](recipes.md) and the generated [Recipes reference](../reference/recipes.md)
for every option.

| Area | Builders / helpers |
| --- | --- |
| LLM / tools | `llm_step`, `create_tool_agent`, `run_tool_loop` (deprecated compat), `ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`, `make_observation_read_tool`, `parse_textual_tool_calls`, `parse_tool_calls_with_textual`, `looks_like_tool_markup` |
| Flow / control | `add_router`, `add_approval_gate`, `add_approval_interpreter`, `add_approval_clarifier`, `ApprovalState`, `ApprovalReasonCode`/`APPROVAL_REASON_CODES`, `add_status_transition`, `add_plan_execute`, `add_reflection_loop` |
| Memory / conversation | `add_window_summarizer`, `add_window_pruner`, `add_rolling_digest_summarizer`, `add_token_budget_compactor`, `llm_summarizer`, `llm_digest_summarizer`, `TokenBudgetHistoryCompactor`, `HeuristicTokenCounter`, `TokenCounter`, `history_tokens`/`message_tokens`/`truncate_to_tokens`, `add_turn_context`, `Conversation`, `ConversationMessage`, `Transcript`, `MessageSpec`, `TurnContext`, `TurnFacts` |
| Token counters (`reactifact.token_counters`) | `CachingTokenCounter`, `TiktokenTokenCounter`, `AnthropicTokenCounter`, `GeminiTokenCounter`, `HttpTokenCounter`, `TokenCountError` |
| Retrieval / sources | `add_search_sources`, `search_sources`, `source_ref_id`, `add_materialize_doc` |
| Cleanup / seed | `add_scoped_cleanup`, `add_keyed_cleanup`, `add_cleanup_plan`, `add_ephemeral_cleanup`, `add_prefixed_cleanup`, `add_seed_request`, `add_seed_identity` |
| Composition | `map_reduce`, `MapTask`, `MapResult`, `MapPlan`, `MapReduced`, `MapReduceResult`, `swarm`, `Handoff`, `SwarmResult`, `SwarmError`, `SwarmLimit`, `SwarmCycle` |
| Helpers | `find`, `find_all`, `correlation_id_of`, `keyword_score`, `stem`, `stem_words`, `EN_STOPWORDS`, `changed_fields`, `earliest_stage`, `downstream_fields`, `MemoryStore`, `MemoryRecord`, `MemoryHit`, `record_hash`, `Skill`, `load_skills`, `match_skills`, `EffectLedger`, `EffectIntent`, `EffectAttempt` (attempt statuses incl. `unknown` + `receipt`), `IntentStatus`, `EffectLockTimeout`, `EffectOperationLocked`, `PruneReport`, `POSTGRES_LEDGER_DDL`, `PostgresEffectLedger`, `LedgerMigration`, `POSTGRES_LEDGER_MIGRATIONS`, `apply_postgres_ledger_migrations`, `postgres_ledger_ddl`, `LedgerOutboxDispatcher` |

## Tools, providers and prompts

| Area | Symbols |
| --- | --- |
| Tools (`reactifact.tools`) | `Tool`, `FunctionTool`, `tool`, `ToolOutput`, `ToolError`, `ToolAnswer`, `Observation`, `ToolUse`, `ToolUseHITL`, `ToolLoop` (`history_max_tokens=`, `tool_pacing=`), `ToolLoopResult`, `ToolLoopEvent` (`RoundStarted`, `RoundEnded`, `ToolCallsReady`, `TextDelta`, `ToolCallDeltaEvent`, `ReasoningDelta`, `ToolCallStarted`, `ToolResultReady`, `ObservationsFolded`, `FinalAnswer`), `ToolPolicy`, `DefaultToolPolicy`, `ToolPolicyDecision`, `evaluate_tool_policy`, `policy_guard`, `ToolPacing`, `ToolRateLimit`, `CircuitBreakerPolicy`, `TokenBudgetHistoryCompactor`, `history_tokens`/`message_tokens`/`truncate_to_tokens`, `ToolObservation`, `execute_tool`, `native_complete`, `native_stream` |
| Providers (`reactifact.providers`) | `LLMProvider`, `EmbeddingProvider`, `LLMRequest`, `LLMResponse`, `LLMResponseChunk`, `ToolCallDelta`, `Message`, `Role`, `LLMSpec`, `EmbeddingSpec`, `OpenAICompatProvider`, `AnthropicProvider`, `GeminiProvider`, vendor factories, `FakeLLM`, `FakeEmbedder`, `ScriptedLLM`/`QueueLLM` |
| Structured output | `structured_llm`, `json_schema_llm`, `StructuredLLM`, `llm_reply`, `parse_structured` |
| Prompts (`reactifact.prompts`) | `PromptTemplate`, `MessagesPrompt`, `PromptSequence`, `PromptPair` |
| Caching/routing | `CachingLLM`, `KVCache`, `RouterLLM`, `retryable_only` |
| Masking | `MaskingLLM` (`reactifact.masking`) |
| Sources (`reactifact.sources`) | `Source`, `SourceRef`, `FileSystemSource`, `CSVSource`, `JSONSource`, `SQLiteSource`, `WebSource` |
| MCP (`reactifact.mcp`) | `MCPClient`, `MCPTool`, `MCPRequestInfo`, `MCPTraceConfig`, `MCPTraceContext`, `McpToolCall`, `mcp_columns`, `mcp_stdio_client`, `mcp_http_client`, `mcp_stdio_tools`, `mcp_http_tools`, `mcp_tools`, `create_mcp_server` |
| A2A (`reactifact.a2a`) | `A2AClient`, `A2AAgentTool`, `a2a_tool`, `remote_agent`, `create_a2a_router` |

## Testing, evaluation and verification

| Area | Symbols |
| --- | --- |
| Testing (`reactifact.testing`) | `ScenarioLab` (`application`, `from_trace`), `Scenario`, `ScenarioResult`, `ScenarioReport`, `ScenarioEvent`, `TraceScenario` (`written_types`, seed filters/redaction/`max_string_chars`, `verify(golden=...)`), `scenario_from_trace`, `FixtureAnchor`/`FixtureManifest`/`FixtureCase`, `CalibrationReport`, `calibrate_extractor`, `run_agents`/`arun_agents`, `capture`, `assert_golden`, `replay_resources`, pytest plugin |
| Evaluation (`reactifact.eval`) | `Dataset`, `Example`, `evaluate`/`aevaluate`, `Evaluator`, `from_metric`, `answer_present`, `provenance_grounded`, `evidence_quality`, `claim_verification`, `answer_coverage`, `calculation_correctness`, `source_coverage`, `confidence_calibration`, `evaluate_retrieval`, `trajectory_match`, `judge_correctness`/`judge_relevance`/`judge_faithfulness`, `llm_judge`, `OnlineEvaluator`, `OnlineEvalConfig` |
| Verification (`reactifact.verify`) | `Verify`, `VerificationResult`, `VerificationFailed` |
| Replay (`reactifact.replay`) | `ReplayLLM`, `RecordingToolRecorder`, `ReplayToolRecorder`, `ReplayMiss`, `verify_run`, `counter_ids`, `replay_context`, `replay_summary` |

## Observability, persistence and control

| Area | Symbols |
| --- | --- |
| Audit & capture (`reactifact.audit`/`reactifact.capture`) | `build_report`, `AuditReport` (`captures`, `table_snapshots`, `replays`, `expectation_manifests`, `expectation_results`, `hash_canonicalization`, `code_version_dirty`), `ExpectationManifest`, `ExpectationResult`, `ExpectationViolation`, `CaptureReceipt`, `ReplayRecord`, `context_hash`, `data_hash`, `artifact_hash`, `canonical_json`, `register_canonicalizer`, `SourceCapture`, `ExtractorIdentity`, `CaptureStatus`, `ResolvedSource`, `CaptureStore`, `FileCaptureStore`, `InMemoryCaptureStore`, `build_capture`, `verify_capture_bytes`, `verify_extraction`, `Attestation`, `verify_attestation`, `HmacAttestationVerifier`, `HttpAttestationVerifier`, `attestation_signing_payload`, `duplicate_attestation_keys`, `duplicate_attestation_outputs`, `capture_from_metadata`, `TableSnapshot`, `TableRead`, `WarehouseSource`, `SQLiteWarehouseSource`, `PostgresWarehouseSource`, `build_table_snapshot`, `table_query_digest`, `verify_table_snapshot`, `verify_table_snapshot_bytes` |
| Tracing (`reactifact.tracing`) | `Tracer`, `CompositeTracer`, `TraceStore`, `PostgresStore`, `AgentSpan`, `RunTrace`, `LLMCall` (incl. `reasoning`), `OperationKind`, `OperationRun`, `ToolRun`, `TraceLimits`, `TraceColumn`, `chat_columns`, `TraceDiff`, `diff_traces`, `diff_traces_many`, `TraceEvent`, `TraceEventBus`, `Tag`, `OTLPTracer`, `LangfuseTracer`, `create_trace_router` (`/api/events` SSE, `/api/traces/compare?ids=…`, `/traces/compare`) |
| Metrics (`reactifact.metrics`) | `Metrics`, `MetricsTracer`, `create_metrics_router` |
| Sessions/checkpoints | `SessionStore`, `Session`, `SessionView`, `FileKVBackend`, `SQLiteKVBackend`, `PostgreSQLKVBackend`, `CheckpointBackend`, `FileBackend`, `SQLiteBackend` |
| Branching | `Context.branch`, `Context.merge`, `MergeConflict`, `MergePolicy`, `BranchStore` |
| Trust & safety | `GuardrailPolicy`, `ExpectationGuardrail`, `PIIGuardrail`, `InjectionGuardrail`, `DenyListGuardrail`, `PatternGuardrail`, `SizeGuardrail`, `GuardrailViolation`, `Principal`, `PermissionPolicy`, `Access`, `AuthorizationError`, `ToolPolicy`/`DefaultToolPolicy`/`ToolPolicyDecision`, `evaluate_tool_policy`/`policy_guard`, `Quota`, `QuotaTracker`, `QuotaLLM`, `QuotaExceeded` |
| Knowledge (`reactifact.knowledge`) | `KnowledgePipeline`, `IndexSource`, connectors, extractors, stores, jobs ledger, `/knowledge` router |
| Web (`reactifact.web`) | `create_http_app`, `create_chat_app`, `create_chat_router`, `create_pipeline_router`, `create_workspace_app`, `create_observability_router`, `mount_observability`, `ChatRoutes`, `PipelineRoutes`, `SSEEvent`, `sse`, `sse_stream`, `create_sse_response` |
| Visualization (`reactifact.viz`) | `blueprint`, `context_to_mermaid`, `trace_to_mermaid`, `trace_provenance_to_mermaid` |

Postgres-backed stores (`PostgresStore`, `PostgreSQLKVBackend`,
`PostgresDocumentArchive`, `PostgresJobLedger`, `PostgresEffectLedger`,
`PgVectorIndex`) default to the `reactifact` schema; pass `schema="public"` or
`schema=None` for legacy search_path tables, or another simple identifier for a
custom namespace. `PostgresPool` (`reactifact.postgres`; connection lease
`acquire()`/`connection()`, `ping()`, `aclose()`) can be shared via `pool=`
between `PostgresStore` and `PostgreSQLKVBackend`; borrowed pools stay open
when a store closes.

## CLI

```bash
reactifact validate MODULE[:factory] --strict
reactifact graph MODULE[:factory]
reactifact contracts MODULE[:factory] --format table --snapshot wiring.json
reactifact run MODULE[:factory] "seed text"
reactifact trace [TRACES_DB] [RUN_ID] --why --wiring MODULE[:factory]
reactifact quarantine [TRACES_DB] --status unresolved --fail-on-open
reactifact quarantine [TRACES_DB] --disposition acknowledged --marker ID --actor ops --reason "reviewed"
reactifact scenario MODULE --mode replay
reactifact scenario --from-trace TRACES_DB --run-id ID --output scenario.json
reactifact scenario --dsn postgresql://... --run-id ID --output scenario.json \
  --seed-type TYPE --redact-field FIELD --max-string-chars N --request-json JSON
reactifact check MODULE[:factory] --evals evals/qa.json --overall 0.8
reactifact replay SESSIONS_DB
reactifact branch SESSIONS_DB SESSION list
reactifact knowledge sync|jobs ...
reactifact skills list|install|show
reactifact demo
```
