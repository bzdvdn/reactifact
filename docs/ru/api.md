# API reference

У `reactifact` одна поверхность авторинга — типизированный по портам **`Flow`**.
Эта страница — карта публичных слоёв; полные сигнатуры, типы и docstrings
генерируются из исходников в [auto-generated reference](../reference/index.md)
(включая [Recipes](../reference/recipes.md), [Knowledge](../reference/knowledge.md),
[Evaluation](../reference/eval.md), [Sources](../reference/sources.md),
[Providers](../reference/providers.md), [Tracing](../reference/tracing.md)).

## Стабильность

`tests/test_public_api.py` фиксирует `reactifact.__all__` и канонические
submodule-экспорты (`reactifact.flow`, `reactifact.recipes`, `reactifact.chat`,
`reactifact.tools.use`, `reactifact.eval`, `reactifact.providers`,
`reactifact.tracing`, `reactifact.knowledge`, `reactifact.masking`,
`reactifact.audit`, `reactifact.redaction`, `reactifact.viz`,
`reactifact.web`, `reactifact.testing`, `reactifact.a2a`, `reactifact.mcp`,
`reactifact.replay`, `reactifact.verify`, `reactifact.metrics`,
`reactifact.guardrails`, `reactifact.authz`, `reactifact.quota`, …). Всё, чего
нет в `__all__`, — деталь реализации. Breaking changes фиксируются в
`CHANGELOG.md` в разделе `### Breaking`.

## Авторинг: `Flow`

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

| Символ | Роль |
| --- | --- |
| `Flow(name="flow", *, allow_cycles=False)` | объект авторинга типизированного графа |
| `flow.stage(name="", *, reopen=False, wake="turn")` | открыть именованную стадию исполнения и вернуть builder `FlowStage` (`stage.node(...)`, `stage.output(...)`); рецепты принимают `Flow` или `FlowStage` |
| `flow.stages` | скомпилированные runtime-`Stage` в порядке объявления |
| `flow.input(Model)` | объявить внешний типизированный входной порт |
| `flow.watch(Model)` | observe-only типизированный порт |
| `flow.node(fn, *, name=, inputs=, provenance=, scope=, priority=, concurrency_limit=, capabilities=, retry=, timeout=, expectations=, aggregate_expectations=, on_expectation_violation=, quarantine_policy=)` | смонтировать sync/async typed callable; возвращает `NodeHandle` |
| `flow.chain(source, *steps)` / `stage.chain(source, *steps)` | sugar для линейной типизированной проводки: монтирует callable-шаги (или использует готовые `NodeHandle`), связывает единственный совместимый несвязанный параметр шага с предыдущим выходом и возвращает последний `NodeHandle`; неоднозначное/отсутствующее совпадение — `TypeError`; это обычная реактивная проводка по `created` |
| `flow.fanout(source, *steps)` / `stage.fanout(source, *steps)` | монтирует несколько независимых потребителей одного source (callable или готовые `NodeHandle`), авто-привязывая единственный совместимый несвязанный параметр каждой ветки; возвращает упорядоченный `tuple[NodeHandle, ...]`; неоднозначное/отсутствующее совпадение — `TypeError` с rollback; обычная реактивная проводка |
| `NodeHandle` | типизированные порты `.created` / `.updated` / `.changed` / `.deleted`; `.case(Model)` для union-результатов; `.in_(Model)` для `connect` |
| `Port[T]` | `.created`, `.updated`, `.changed`, `.deleted`; `.where(pred)`, `.debounce()`, `.readonly()`, `.subclasses()`, `.trigger` |
| `flow.any_of(*ports)` / `flow.join(*ports, key=..., debounce=..., on_duplicate=...)` | fan-in альтернатив / коррелированный all-of барьер; дубликат типа отклоняется, неоднозначные runtime-совпадения дают `AmbiguousJoinError`, если не задан явный `LatestBy(...)`/селектор |
| `AmbiguousJoinError` / `JoinCandidate` / `LatestBy` | ошибка неоднозначного join (кандидаты, agent, event, run/generation, context hash, `to_dict()`) и явная политика latest-by (`reactifact` / `reactifact.consume`) |
| `verify_replay_state` / `ReplayStateMismatch` / `ReplayDrift` | проверка same-Context retry: жёсткий отказ при несовпадении `context_sha256` с drift по пропавшим/изменённым/новым `JoinCandidate`; `allow_drift=True` требует reason/actor и помечает `fresh_after_drift`; опциональный namespaced `reason_code` через write-strict/read-tolerant registry (`register_replay_reason_code`, `deprecate_replay_reason_code`, `classify_replay_reason_code`, `export_replay_reason_codes`) |
| `record_replay_provenance` / `ReplayRecord` | пишет результат replay/drift в Context; `AuditReport.replays` (JSON/Markdown) отличает настоящий replay от fresh run с принятым drift |
| `Expectation` / `AggregateExpectation` / `ExpectationOp` / `AggregateOp` / `ExpectationAction` | предзарегистрированные ожидания на артефакт и кросс-артефактные агрегатные ожидания через `flow.node(...)`; `artifact_type` принимает модель-класс или строку, хранит отображаемое имя + канонический `artifact_type_id` (`type_id_of`), legacy-строки сохраняют матчинг/digest'ы 0.46; enum-операции и `BLOCK`/`FLAG`/`QUARANTINE`; `ExpectationRegistry` фиксирует версионированные определения `(id, version)`; `ExpectationGuardrail` композируется с `GuardrailPolicy` |
| `ExpectationWaiver` / `flow.waive_expectation(...)` / `flow.expectation_waivers()` | append-only waivers (`reason`, `actor`, `expires_at` или `indefinite`), видимые в `describe()`/validation/trace; истёкшие дают `waiver_expired`; per-expectation `severity`/`warn_until`/`owner` |
| `ExpectationStageAck` / `flow.acknowledge_stage_promotion(...)` / `flow.expectation_stage_acks()` | scoped-подтверждение `expectation_stage_promoted` (привязано к config digest + `warn_until`, reason/actor, expiry или явный indefinite); подавляет только notice, но не effective gate; видно в `describe()`/validation |
| `ExpectationWaiverPolicy` / `WaiverPolicyViolation` / `waiver_renewal_statuses` | per-flow политика продления waiver'ов (`max_self_renewals`, `require_distinct_after`), warning `waiver_self_renewal_repeated` и отклонение/ошибка `waiver_distinct_approver_required`; счётчики видны в `describe()`/`/contracts` |
| `QuarantineMarker` / `quarantine_markers` / `is_quarantined` / `QuarantineDispositionKind` / `QuarantineDisposition` / `QuarantineQueueStatus` / `quarantine_queue` / `quarantine_queue_entries` / `quarantine_dispositions` / `record_quarantine_disposition` / `record_quarantine_compensation` / `QuarantineRetentionPolicy` / `prune_quarantine` / `QuarantinePruneReport` | явный маркер карантина для `QUARANTINE`-ошибок (без retroactive undo; `owner` из `Expectation.owner`), opt-in `quarantine_policy="skip"|"propagate"`, очередь disposition/claim (`acknowledged`/`compensated`/`released`/`expired`, StrEnums) и явная компенсация; строки обзора отдают owner/status/age; детерминированный admin retention стирает возрастные payload через `Context.erase` + `Tombstone`, сохраняя маркеры по умолчанию и отклоняя unresolved/protected/missing, пока не задан `unresolved="expire"` |
| `flow.connect(source, target)` | привязать source-порт к input-порту ноды |
| `flow.output(port)` | пометить терминальный порт |
| `flow.groups` / `flow.pipeline` | кэшированные скомпилированные группы / снимок определения (`turn_schedule` — `StagedSchedule`, если объявлены стадии) |
| `flow.validate(...)` / `flow.wiring(...)` / `flow.describe()` / `flow.mermaid()` / `flow.artifacts()` | статический контракт/инспекция |
| `CONTRACT_REPORT_SCHEMA_VERSION` / `review_view_from_payload` / `parse_as_of` / `parse_review_within` | contracts payload schema v2 требует `schema_version` + `review_view`; helper'ы различают legacy/strict payloads и парсят явные `as_of`/review-окна |
| `flow.compile(...)` / `flow.run(...)` / `flow.arun(...)` | собрать `Application` или запустить свежий контекст |

Callable ноды принимает типизированные артефактные параметры (`T`, `Artifact[T]`,
`list[T]`, `list[Artifact[T]]`, `T | None`), инжектированные ресурсы или
`Context`. Возвращает модель Pydantic, `Artifact`, `Linked`, `Updated`,
`Deleted`, `Human`, `Outbox`, их список/кортеж или `None`.

### Результаты (`reactifact.flow`)

| Символ | Роль |
| --- | --- |
| `Artifact` | неизменяемый handle `(id, version, data, content_hash)` |
| `Linked(value, links=((relation, target), ...))` | явные провенанс-связи (`relation` принимает `RelationName`, `RelationSpec` или строку) |
| `RelationName` / `RelationSpec` / `RelationRef` / `register_relation` / `is_known_relation` / `default_relations` | core-enum провенанса; зарегистрированный кастомный spec связи (`description`, `include_in_audit`, `aliases`); типизированный ref для авторинга; хелперы валидации и audit-обхода по умолчанию; незарегистрированные имена дают warning в `flow.validate()` и trace decision `unregistered_relation` |
| `Updated(data, *, id, expected_version=None)` | оптимистичное обновление существующего артефакта |
| `Deleted(target, *, reason="")` | удаление + `Deletion` marker |
| `Deletion` | content-free marker обычного удаления |
| `Human[Answer](question, *, kind="general", notes=, id=)` | HITL `PendingQuestion` со схемой из `Answer` |
| `Outbox(payload, *, kind=, idempotency_key, id=)` | поставить `PendingAction` для dispatcher |
| `DeletionEvent[T]` | payload `.deleted`-порта |
| `Unscoped()` | `Annotated`-маркер чтения подходящих артефактов вне correlation scope |

## Context и артефакты

| Символ | Роль |
| --- | --- |
| `Context` | версионируемое состояние артефактов, граф провенанса, ресурсы; `get`, `latest`, `list_artifacts`, `related`, `why`, `sources`, `pending_questions`, `resume`, `pending_actions`, `mark_dispatched`, `mark_failed`, `mark_unknown`, `retry_action`, `resolve_action`, `announce`, `diff`, `checkout`, `branch`, `merge` |
| `RuntimeResources` | провайдеры, источники, клиенты, authz, метрики, бюджеты; `register(Type, instance, owned=False)`, `get/require/has`, `from_env()`, `aclose()` |
| `ResourceContext` / `ResourcesFactory` / `ResourcesSpec` | типы для `RunConfig.resources` |
| `ResourceKey[T]` | типизированный ключ для дублирующихся ресурсов; `Annotated[T, KEY]` |
| `ArtifactKey` | стабильная схема id `ArtifactKey(Model, prefix="answer", field="query_id")` |
| `CurrentRequest` / `current_request()` | mapping активного `Runtime.arun(request=...)` |
| `ArtifactConflict` | ошибка оптимистичной конкуренции |
| `ContextCheckpoint` / `Commit` / `Read` / `Write` | история/коммиты |
| `Patch` / `Create` / `Update` / `Delete` / `Link` / `Unlink` | низкоуровневый change-set и операции |
| `Effects` / `Handle` | низкоуровневый слот пакетных/условных записей в ноде |
| `Deleted` / `Updated` / `Human` / `Outbox` / `Deletion` | типизированные результаты ноды (также top-level) |
| `Progress` / `ProgressEvent` | эфемерный UI-статус через `context.announce` |
| `PendingQuestion` / `PendingAction` / `QuestionKind` | артефакты HITL и outbox; `PendingAction.status` — `pending`/`dispatched`/`failed`/`unknown`, `PendingAction.receipt` хранит опциональный receipt провайдера |
| `DispatchOutcome` / `DispatchFailedError` / `DispatchUnknownError` | контракт исхода dispatcher'а: верните `None` или `DispatchOutcome.delivered(...)`, `DispatchOutcome.failed(...)` для доказанного отсутствия эффекта, `DispatchOutcome.unknown(...)` для неопределённого внешнего исхода; неклассифицированное исключение становится `unknown`; reconciliation — через `Context.resolve_action(...)` |
| `validate_answer` / `AnswerValidationError` | валидация HITL-ответа по `resolution_schema` (`errors`) до resume |
| `Budget` / `RunOutcome` / `RunStats` / `RetryPolicy` | лимиты запуска, исходы, ретраи |

## Application, chat и конфигурация

| Символ | Роль |
| --- | --- |
| `Application` | исполняемое приложение из `flow.compile(...)`; `run/arun/astream`, `run_context`, `answer`, `chat`, `http`, `router`, `daemon`, `as_tool`, `test_client`, `override`, `validate`, `describe`, `mermaid` |
| `RunConfig` | `resources`, `budget`, `tracer`, `traces`, `trace_sample`, `max_concurrency`, `isolate_errors`, `on_agent_error`, `lifespan`, `drain_unmatched_events`, `post_turn` |
| `RunResult` | `.context`, `.runs`, `.outcome`, `.latest(Type)`, `.sources(artifact)`, `.hash`, `.trace_id`, `.trace()` |
| `Chat` | chat-фасад над `Flow`/`Application`: `invoke`, `stream`, `respond`, `respond_stream`, `history`, `answer`, `session`, `router`, `http`, `test_client`, `resume_pending` |
| `ChatMemory` (`reactifact.chat`) | ограниченная память (`keep`, `summarize`+`summary_type`, `compact_commits`, `message_type(s)`) |
| `SessionStore` / KV backends | долговечные сессии на file/SQLite/Postgres |
| `Invocation` / `Turn` | retry-safe identity запроса и обёртка хода чата |
| `Daemon` | interval-runner из `app.daemon(...)` |

## Рецепты (`reactifact.recipes`)

Builder'ы монтируются на `Flow` и возвращают типизированные порты/handle'ы. См.
[Рецепты](recipes.md) и сгенерированный [Recipes reference](../reference/recipes.md).

| Область | Builder'ы / хелперы |
| --- | --- |
| LLM / tools | `llm_step`, `create_tool_agent`, `run_tool_loop` (deprecated compat), `ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`, `make_observation_read_tool`, `parse_textual_tool_calls`, `parse_tool_calls_with_textual`, `looks_like_tool_markup` |
| Flow / control | `add_router`, `add_approval_gate`, `add_approval_interpreter`, `add_approval_clarifier`, `ApprovalState`, `ApprovalReasonCode`/`APPROVAL_REASON_CODES`, `add_status_transition`, `add_plan_execute`, `add_reflection_loop` |
| Память / диалог | `add_window_summarizer`, `add_window_pruner`, `add_rolling_digest_summarizer`, `add_token_budget_compactor`, `llm_summarizer`, `llm_digest_summarizer`, `TokenBudgetHistoryCompactor`, `HeuristicTokenCounter`, `TokenCounter`, `history_tokens`/`message_tokens`/`truncate_to_tokens`, `add_turn_context`, `Conversation`, `ConversationMessage`, `Transcript`, `MessageSpec`, `TurnContext`, `TurnFacts` |
| Token counters (`reactifact.token_counters`) | `CachingTokenCounter`, `TiktokenTokenCounter`, `AnthropicTokenCounter`, `GeminiTokenCounter`, `HttpTokenCounter`, `TokenCountError` |
| Retrieval / sources | `add_search_sources`, `search_sources`, `source_ref_id`, `add_materialize_doc` |
| Cleanup / seed | `add_scoped_cleanup`, `add_keyed_cleanup`, `add_cleanup_plan`, `add_ephemeral_cleanup`, `add_prefixed_cleanup`, `add_seed_request`, `add_seed_identity` |
| Композиция | `map_reduce`, `MapTask`, `MapResult`, `MapPlan`, `MapReduced`, `MapReduceResult`, `swarm`, `Handoff`, `SwarmResult`, `SwarmError`, `SwarmLimit`, `SwarmCycle` |
| Хелперы | `find`, `find_all`, `correlation_id_of`, `keyword_score`, `stem`, `stem_words`, `EN_STOPWORDS`, `changed_fields`, `earliest_stage`, `downstream_fields`, `MemoryStore`, `MemoryRecord`, `MemoryHit`, `record_hash`, `Skill`, `load_skills`, `match_skills`, `EffectLedger`, `EffectIntent`, `EffectAttempt` (статусы attempts включая `unknown` + `receipt`), `IntentStatus`, `EffectLockTimeout`, `EffectOperationLocked`, `PruneReport`, `POSTGRES_LEDGER_DDL`, `PostgresEffectLedger`, `LedgerMigration`, `POSTGRES_LEDGER_MIGRATIONS`, `apply_postgres_ledger_migrations`, `postgres_ledger_ddl`, `LedgerOutboxDispatcher` |

## Tools, providers и prompts

| Область | Символы |
| --- | --- |
| Tools (`reactifact.tools`) | `Tool`, `FunctionTool`, `tool`, `ToolOutput`, `ToolError`, `ToolAnswer`, `Observation`, `ToolUse`, `ToolUseHITL`, `ToolLoop` (`history_max_tokens=`, `tool_pacing=`), `ToolLoopResult`, `ToolLoopEvent` (`RoundStarted`, `RoundEnded`, `ToolCallsReady`, `TextDelta`, `ToolCallDeltaEvent`, `ReasoningDelta`, `ToolCallStarted`, `ToolResultReady`, `ObservationsFolded`, `FinalAnswer`), `ToolPolicy`, `DefaultToolPolicy`, `ToolPolicyDecision`, `evaluate_tool_policy`, `policy_guard`, `ToolPacing`, `ToolRateLimit`, `CircuitBreakerPolicy`, `TokenBudgetHistoryCompactor`, `history_tokens`/`message_tokens`/`truncate_to_tokens`, `ToolObservation`, `execute_tool`, `native_complete`, `native_stream` |
| Providers (`reactifact.providers`) | `LLMProvider`, `EmbeddingProvider`, `LLMRequest`, `LLMResponse`, `LLMResponseChunk`, `ToolCallDelta`, `Message`, `Role`, `LLMSpec`, `EmbeddingSpec`, `OpenAICompatProvider`, `AnthropicProvider`, `GeminiProvider`, vendor factories, `FakeLLM`, `FakeEmbedder`, `ScriptedLLM`/`QueueLLM` |
| Structured output | `structured_llm`, `json_schema_llm`, `StructuredLLM`, `llm_reply`, `parse_structured` |
| Prompts (`reactifact.prompts`) | `PromptTemplate`, `MessagesPrompt`, `PromptSequence`, `PromptPair` |
| Кэш/роутинг | `CachingLLM`, `KVCache`, `RouterLLM`, `retryable_only` |
| Masking | `MaskingLLM` (`reactifact.masking`) |
| Sources (`reactifact.sources`) | `Source`, `SourceRef`, `FileSystemSource`, `CSVSource`, `JSONSource`, `SQLiteSource`, `WebSource` |
| MCP (`reactifact.mcp`) | `MCPClient`, `MCPTool`, `MCPRequestInfo`, `MCPTraceConfig`, `MCPTraceContext`, `McpToolCall`, `mcp_columns`, `mcp_stdio_client`, `mcp_http_client`, `mcp_stdio_tools`, `mcp_http_tools`, `mcp_tools`, `create_mcp_server` |
| A2A (`reactifact.a2a`) | `A2AClient`, `A2AAgentTool`, `a2a_tool`, `remote_agent`, `create_a2a_router` |

## Тестирование, оценка и верификация

| Область | Символы |
| --- | --- |
| Testing (`reactifact.testing`) | `ScenarioLab` (`application`, `from_trace`), `Scenario`, `ScenarioResult`, `ScenarioReport`, `ScenarioEvent`, `TraceScenario` (`written_types`, seed filters/redaction/`max_string_chars`, `verify(golden=...)`), `scenario_from_trace`, `FixtureAnchor`/`FixtureManifest`/`FixtureCase`, `CalibrationReport`, `calibrate_extractor`, `run_agents`/`arun_agents`, `capture`, `assert_golden`, `replay_resources`, pytest plugin |
| Evaluation (`reactifact.eval`) | `Dataset`, `Example`, `evaluate`/`aevaluate`, `Evaluator`, `from_metric`, `answer_present`, `provenance_grounded`, `evidence_quality`, `claim_verification`, `answer_coverage`, `calculation_correctness`, `source_coverage`, `confidence_calibration`, `evaluate_retrieval`, `trajectory_match`, `judge_correctness`/`judge_relevance`/`judge_faithfulness`, `llm_judge`, `OnlineEvaluator`, `OnlineEvalConfig` |
| Verification (`reactifact.verify`) | `Verify`, `VerificationResult`, `VerificationFailed` |
| Replay (`reactifact.replay`) | `ReplayLLM`, `RecordingToolRecorder`, `ReplayToolRecorder`, `ReplayMiss`, `verify_run`, `counter_ids`, `replay_context`, `replay_summary` |

## Наблюдаемость, персистентность и контроль

| Область | Символы |
| --- | --- |
| Audit & capture (`reactifact.audit`/`reactifact.capture`) | `build_report`, `AuditReport` (`captures`, `table_snapshots`, `replays`, `expectation_manifests`, `expectation_results`, `hash_canonicalization`, `code_version_dirty`), `ExpectationManifest`, `ExpectationResult`, `ExpectationViolation`, `CaptureReceipt`, `ReplayRecord`, `context_hash`, `data_hash`, `artifact_hash`, `canonical_json`, `register_canonicalizer`, `SourceCapture`, `ExtractorIdentity`, `CaptureStatus`, `ResolvedSource`, `CaptureStore`, `FileCaptureStore`, `InMemoryCaptureStore`, `build_capture`, `verify_capture_bytes`, `verify_extraction`, `Attestation`, `verify_attestation`, `HmacAttestationVerifier`, `HttpAttestationVerifier`, `attestation_signing_payload`, `duplicate_attestation_keys`, `duplicate_attestation_outputs`, `capture_from_metadata`, `TableSnapshot`, `TableRead`, `WarehouseSource`, `SQLiteWarehouseSource`, `PostgresWarehouseSource`, `build_table_snapshot`, `table_query_digest`, `verify_table_snapshot`, `verify_table_snapshot_bytes` |
| Tracing (`reactifact.tracing`) | `Tracer`, `CompositeTracer`, `TraceStore`, `PostgresStore`, `AgentSpan`, `RunTrace`, `LLMCall` (вкл. `reasoning`), `OperationKind`, `OperationRun`, `ToolRun`, `TraceLimits`, `TraceColumn`, `chat_columns`, `TraceDiff`, `diff_traces`, `diff_traces_many`, `TraceEvent`, `TraceEventBus`, `Tag`, `OTLPTracer`, `LangfuseTracer`, `create_trace_router` (`/api/events` SSE, `/api/traces/compare?ids=…`, `/traces/compare`) |
| Metrics (`reactifact.metrics`) | `Metrics`, `MetricsTracer`, `create_metrics_router` |
| Сессии/чекпоинты | `SessionStore`, `Session`, `SessionView`, `FileKVBackend`, `SQLiteKVBackend`, `PostgreSQLKVBackend`, `CheckpointBackend`, `FileBackend`, `SQLiteBackend` |
| Ветвление | `Context.branch`, `Context.merge`, `MergeConflict`, `MergePolicy`, `BranchStore` |
| Trust & safety | `GuardrailPolicy`, `ExpectationGuardrail`, `PIIGuardrail`, `InjectionGuardrail`, `DenyListGuardrail`, `PatternGuardrail`, `SizeGuardrail`, `GuardrailViolation`, `Principal`, `PermissionPolicy`, `Access`, `AuthorizationError`, `ToolPolicy`/`DefaultToolPolicy`/`ToolPolicyDecision`, `evaluate_tool_policy`/`policy_guard`, `Quota`, `QuotaTracker`, `QuotaLLM`, `QuotaExceeded` |
| Knowledge (`reactifact.knowledge`) | `KnowledgePipeline`, `IndexSource`, connectors, extractors, stores, jobs ledger, `/knowledge` router |
| Web (`reactifact.web`) | `create_http_app`, `create_chat_app`, `create_chat_router`, `create_pipeline_router`, `create_workspace_app`, `create_observability_router`, `mount_observability`, `ChatRoutes`, `PipelineRoutes`, `SSEEvent`, `sse`, `sse_stream`, `create_sse_response` |
| Visualization (`reactifact.viz`) | `blueprint`, `context_to_mermaid`, `trace_to_mermaid`, `trace_provenance_to_mermaid` |

PostgreSQL-хранилища (`PostgresStore`, `PostgreSQLKVBackend`,
`PostgresDocumentArchive`, `PostgresJobLedger`, `PostgresEffectLedger`,
`PgVectorIndex`) по умолчанию используют схему `reactifact`; передайте
`schema="public"` или `schema=None` для legacy-таблиц search_path либо другое
простое имя для своего namespace. `PostgresPool` (`reactifact.postgres`;
аренда соединения `acquire()`/`connection()`, `ping()`, `aclose()`) можно
передавать через `pool=` в `PostgresStore` и `PostgreSQLKVBackend`; закрытие
заимствующего store'а пул не закрывает.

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
reactifact scenario --dsn postgresql://... --run-id ID --output scenario.json
reactifact check MODULE[:factory] --evals evals/qa.json --overall 0.8
reactifact replay SESSIONS_DB
reactifact branch SESSIONS_DB SESSION list
reactifact knowledge sync|jobs ...
reactifact skills list|install|show
reactifact demo
```
