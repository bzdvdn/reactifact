# Наблюдаемость

Каждый запуск фиксирует трейс. Трейсы *наблюдаемы по умолчанию*: демо-дашборды
работают офлайн без внешних сервисов, а трейсы дополнительно можно отправлять в
Langfuse или Postgres.

## Что содержит трейс

`RunTrace` — один запуск runtime (до завершения `astream`/`run`):

- **Спаны агентов** (`AgentSpan`) — что делал каждый агент: чтения и записи
  артефактов, суммарные ключ/значение патча, который он произвёл,
  тип-потребитель, разбудивший агента (`event_artifact_type`), какие шаги
  реально отработали (`produces`: имя, число операций, задержка) и какие
  инструменты он вызвал (`tools`: `ToolRun` имя/produce/задержка/статус/
  размер/output — аргументы opt-in, output усекается/редактируется политикой
  трейса). Дашборд, OTLP (`reactifact.tracing`) и Langfuse
  (`langfuse.observation.metadata.tools`) несут тот же список; Langfuse/OTLP
  дополнительно дают child-span на каждый тул, размещённый по
  `ToolRun.started_at` (параллельные вызовы перекрываются). Аргументы по
  умолчанию не пишутся — включите `RuntimeResources(record_tool_args=True)`
  (вычищаются `redactor=`). `Tool.execute` инструментируется на классе, поэтому
  прямой вызов внутри шага попадает в тот же `tools`, что и `execute_tool`.
- **Контракт agent** (`AgentContract`) — объявленные `consumes`/`produces`/
  `tools`/`priority` и конкретный `event_artifact_id`. В Work-view видны
  отдельные списки `consumes → produces`: элементы, которые объявлены, но не
  запускались, показаны приглушённо; клик по чипу оставляет только спаны,
  связанные с этим consume/produce/tool.
- **LLM-вызовы** (`LLMCall`) — промпты, ответы (урезанные), расход токенов,
  задержки, шаг (`LLMCall.step`), инструменты, переданные в запросе
  (`available_tools`), и сырые `tool_calls` от модели — видно, «модель не
  вызвала инструмент» или «инструмент ей не передали»; `temperature`/
  `max_tokens`/`response_format` тоже записываются. Reasoning/thinking
  провайдера хранится отдельно в `LLMCall.reasoning` (редактируется и
  обрезается как `response`). Waterfall вкладывает вызов в этот шаг.
- **Knowledge-операции** (`OperationRun`) — не-LLM и не-tool работа внутри шага
  при активном trace: embedding (`OperationKind.EMBEDDING`), index
  search/upsert/keyword/count (`OperationKind.INDEX`),
  `knowledge.query`/`query_by_vector` (`OperationKind.RETRIEVAL`) и команды
  песочницы (`OperationKind.SANDBOX`). `OperationKind` — `StrEnum`
  (экспортируется из `reactifact.tracing`); в trace пишутся обычные строки,
  кастомные строковые виды по-прежнему допустимы. В attributes — counts,
  dimensions, cache hits, `top_k`, число результатов,
  `filters`, `principals_count`, `min_score`, `max_per_document`, флаги
  `rerank`/`mmr` и текст retrieval/keyword-запроса (проходит redactor и
  обрезку); у embedding ещё `provider_signature` и `model`. Тексты embedding'а
  и векторы не пишутся. `KnowledgePipeline` и `query()` ставят
  обёртки автоматически;
  кастомные embedder/index — через
  `instrument_embedder`/`instrument_indexer`. Sync/инжест вне runtime
  активного trace не имеют и остаются в логах. У операций есть `id`,
  `parent_id` и `depth`, поэтому embedding/index вкладываются в вызвавший их
  `knowledge.query`. Langfuse и OTLP получают child-span на каждую операцию
  (с правильным parent), а их LLM-generation — `available_tools`/
  `tool_calls`/`parse_mode` и параметры запроса.
- **Тайминги и порядок** — вся причинная цепочка запуска по порядку. У span'ов
  агентов, шагов (`StepRun.started_at`), LLM-вызовов (`LLMCall.started_at`) и
  инструментов (`ToolRun.started_at`) есть wall-clock старт, поэтому timeline
  расставляет параллельную работу и вложенные вызовы без догадок.

Большой run читается постранично: `get(span_limit=…, span_offset=…)` (по
умолчанию 500) отдаёт `span_total`/`has_more_spans`, detail-UI догружает
страницы, а Mermaid строится только по ограниченному окну. Write-time лимиты
(`Tracer(limits=TraceLimits(...))`) помечают трейс `trace_truncated` вместо
неограниченного роста. `DELETE /api/traces/{id}` и
`DELETE /api/sessions/{id}` (или `delete_run`/`delete_session`) удаляют плохой
run или сессию; сама сессия остаётся видимой, пока вы не решите её удалить.

`RecordingLLM` оборачивает ваш провайдер бесплатно, поэтому **трекинг LLM-вызовов
не требует кода** — достаточно подключить его при настройке ресурсов.

## Хранение и просмотр

### SQLite-хранилище + веб-дашборд (локально, офлайн)

```python
from reactifact.tracing import TraceStore

store = TraceStore("traces.db")   # SQLite-приёмник; также отдаёт запуски UI
```

Интерфейс стореджа — async (`export`/`query`/`get`); SQLite-ядро выполняется в
рабочем потоке, поэтому один и тот же объект работает и в веб-приложении, и в
обычном синхронном коде.

Дашборд — это FastAPI-роутер, монтируемый на ваше приложение:

```python
from reactifact.tracing.web import create_trace_router

app.include_router(create_trace_router(store), prefix="/traces")
```

Он отдаёт общий app shell (`templates/app.css`): сворачиваемый sidebar
(Traces / Sessions), `/traces` (список запусков с фильтрацией), `/traces/{id}`
(stat-плитки, спаны, чтения, записи, ввод/вывод LLM, тайминги, нативная
**causal chain** (runtime → agent → step → LLM/tool → commit), живая
Mermaid-диаграмма **граф доказательств** — записанные артефакты с рёбрами
провенанса `patch.link`, §34 — и **Contracts**-модал из записанного в каждом
спане `AgentSpan.contract` (declared consumes/steps/tools плюс фактические
steps, writes и skipped decisions), `/sessions` и страницы диалога
`/sessions/{id}` со связным таймлайном запусков. Пример `devops` монтирует этот
роутер и служит эталонным UI.

![Список трейсов: фильтр по outcome и session, у каждой строки — длительность и число спанов.](../img/tracer-list.png)

Открытый запуск начинается с обзора — wall time, work, число спанов, время
LLM/tool, ошибки и токены:

![Обзор запуска: duration, work, spans, LLM/tool time, errors и tokens.](../img/tracer-run-card.png)

У карточки **Work** два вида. **Tree** группирует спаны по stages (если Flow их
объявляет), затем по нодам/агентам, и показывает объявленные шаги и то, что
реально выполнилось: чипы trigger → output, reads/writes, шаги, LLM/tool-вызовы
и вложенные knowledge-операции. Клик по чипу фильтрует видимые спаны:

![Work tree: спаны по агентам (и stages, если они объявлены) с чипами trigger → output, шагами и счётчиками записей.](../img/tracer-run-detail.png)

**Waterfall** ставит `span → step → LLM/tool` на одну временную ось, поэтому
параллельная работа и узкое место по латентности видны сразу:

![Waterfall: span, step, LLM и tool на общей временной оси.](../img/tracer-timeline.png)

**Branches** появляется, когда у запуска есть родитель или дети: показывает
ссылку на родительский run и список дочерних (branch, outcome, duration) из
`/api/traces/{id}/children`. List API принимает фильтры `branch=` и
`parent_run_id=`, а дети отдаются от старых к новым — клиенту не нужно собирать
дерево в памяти.

Обзор запуска использует компактные переносимые stat-плитки. Карточка
**Artifacts** по умолчанию свёрнута; действие `history` открывает широкое
модальное окно со всеми запусками и вхождениями (`read`/`write`/`event`/
relation/HITL) этого артефакта. Действие **Compare** вызывает
`/api/traces/{id}/compare?with=…` и показывает diff метрик, агентов,
артефактов, LLM-ответов и настроенных полей относительно другого запуска.

Запуски чата остаются независимыми (для replay/аудита), а HITL-связи хранятся
явно в трейсах: run записывает id заданных `PendingQuestion` в
`asked_question_ids`, а id возобновлённых вопросов — в `resumed_question_ids`
(плюс совместимый `resumed_question_id`; `Context.resume` помечает следующий
run). `TraceStore`/`PostgresStore` сохраняют эти списки и мигрируют старые базы
автоматически. Таймлайн строится только по строкам/спанам trace-store и не
обращается к `SessionStore`. Страница запуска показывает цепочку **Human in the
loop** только для выбранного run'а (`Asked run → Answered run → answer
artifact`, включая артефакты моста `human:{question_id}`), ограниченную
вопросами, которые этот run задал/возобновил/ответил; исторические чтения
`PendingQuestion` в спанах не создают карточек. `/sessions/{id}` рисует запуски
в хронологическом порядке как транскрипт чата: сообщения пользователя,
HITL-карточки со ссылками между run'ами, ответы ассистента, записи/чтения и
сводки спанов. Чтения в span/commit фиксируют только реально выбранные типовыми
параметрами артефакты (trigger/последний для скалярных входов, все совпадения
для списков), поэтому повторные HITL-запуски остаются компактными.
`GET /api/sessions/{id}/timeline` принимает `include_artifacts=false` и
`include_spans=false` для более лёгкого payload на длинных сессиях, а
`GET /api/traces/{id}?span_limit=…&span_offset=…` догружает спаны лениво.
Таймлайн сессии
намеренно **не** нумерует ходы и не показывает переходы предыдущий/следующий
ход: `session_id` (например UID пользователя) может использоваться повторно
после сброса сессии в приложении, поэтому порядок задаётся id запуска/временем и
HITL-связями, а не сквозным номером хода. Legacy-трейсы без явных списков id
связываются эвристически через `PendingQuestion`/провенанс, один раз на вопрос.

### HITL-леджер и inbox

Для приложений с большим количеством HITL trace-store также ведёт
question-centric таблицу **`hitl_questions`** (SQLite/Postgres), автоматически
производную из тех же трейсов: `asked_question_ids` / `resumed_question_ids`,
`PendingQuestion`-спанов (включая legacy) и артефактов `human:{question_id}`.
Строка хранит вопрос/тип/схему, статус (`waiting` / `answered` / `expired`),
ask/answer-run'ы, время ожидания, ответ и типизированный `resolution_data`,
артефакт ответа, сессию/scope, необязательные actor/channel из metadata
(`user`/`actor`/`answered_by`/`channel`) и дедлайн из
`PendingQuestion.notes["expires_at"]`. SQLite один раз бэкфиллит леджер по
существующим запускам; новые экспорты обновляют его в той же транзакции, что и
трейс. Леджер не подчиняется retention трейсов (и удаляется вместе с сессией).

`GET /api/hitl` отдаёт страницу вопросов с фильтрами (`status`, `kind`, `q`,
`session_id`, `scope`, `agent`, `requested_by`, `answered_by`, `min_wait_ms`,
сортировка/порядок) и статистикой waiting/answered/expired. В дашборде это
страница **`/hitl` (HITL inbox)**: stat-плитки, фильтры статуса/поиска/агента/
минимального ожидания, таблица по одному вопросу на строку и выезжающая панель
деталей с цепочкой
asked → answered → resolution, типизированным ответом, схемой, notes и
ссылками на ask/answer-run'ы и таймлайн сессии. Вкладка **Quarantine queue**
(`/hitl?tab=quarantine`, alias `/quarantine`) показывает unresolved/resolved
`QuarantineMarker` с owner, age, status и формой disposition
(`GET /api/quarantine`, `POST /api/quarantine/disposition`). Общая таблица
`/traces` сохраняет группировку answer-над-ask для отладки на уровне run'ов.

Чтобы заполнять actor-колонки, передавайте `metadata={"user": ..., "channel":
...}` на ходах и `metadata={"answered_by": ..., "channel": ...}` на ответных
ходах; `notes={"expires_at": "<ISO-8601>"}` у `Human[...]`-вопроса помечает
просроченный waiting как `expired`.

**Causal chain** — читаемый вид «почему это произошло»: `Runtime → agent` на
артефакте-триггере, затем каждый шаг с его LLM/tool-вызовами и коммит. Клик по
событию подсвечивает соответствующий span в Tree/Waterfall:

![Causal chain: runtime → agent → step → LLM/tool → commit, с именами шагов.](../img/tracer-causal.png)

### Переносимые отчёты (без FastAPI)

Трейс не привязан к дашборду. `RunTrace` умеет рендериться сам:

```python
trace = await store.get(run_id)
print(trace.to_text())        # терминал
print(trace.to_markdown())    # PR-комментарий / CI summary
print(trace.to_html())        # один self-contained файл
```

CLI делает то же и умеет сравнивать запуски:

```bash
reactifact trace traces.db <run_id> --format text
reactifact trace traces.db <run_id> --format html --out trace.html
reactifact trace traces.db <run_id> --against <other_id>
reactifact trace traces.db <run_id> --why
reactifact trace traces.db <run_id> --why --filter evidence
```

`--why` печатает решения планировщика (`skipped_guard`,
`skipped_missing_input`, `event_unmatched`, `stage_enter`/`stage_settled`,
fallback/outcome); `--filter` сужает список. Тот же список виден на странице
трейса и в `RunTrace.decisions`.

Решения tool-политики тоже записываются: при `ToolLoop(tool_policy=...)` каждый
вызов пишет decision `tool_policy` (reason/код с деталями `action`, `code`,
`tool`, `call_id`, `round`) до `guard_tool`, поэтому заблокированные вызовы в
трейсе и `--why` объясняют, был ли это отказ authz или требование одобрения
(`APPROVAL_REQUIRED`/`FORBIDDEN`). HITL-цикл (`ToolUseHITL(tool_policy=...)` /
`create_tool_agent(hitl=True, tool_policy=...)`) пишет тот же decision
`tool_policy` с деталями `query_id`/`step` до вопроса об одобрении или блокировки.

`flow.compile(config=RunConfig(traces=True))` или `RunConfig(traces="traces.db")` пишет каждый запуск без ручной
сборки `Tracer`; `result.trace_id` и `await result.trace()` читают его обратно.
Это путь без FastAPI: скрипты, ноутбуки и CI используют тот же trace store.

### Аудируемые отчёты и что покрывает `context_hash`

`reactifact.audit.build_report(context, answer)` превращает завершённый запуск
в переносимый отчёт (`AuditReport`, JSON или Markdown): хеш содержимого ответа,
цепочку провенанса с хешами содержимого артефактов, рёбра связей, локаторы
источников и `context_sha256`.

`context_hash` покрывает каноническое **состояние**: версию контекста,
id/тип/версию и канонический хеш содержимого каждого артефакта, а также связи.
Таймстемпы (включая transient-поля конверта вроде `resolved_at` и
`dispatched_at`) исключены, поэтому одинаковое состояние хешируется одинаково.
Это не хеш кода, модели или промпта: другой текст меняет хеш содержимого
артефакта ответа, но семантически то же состояние, полученное другой моделью,
промптом или версией кода, даст тот же хеш.

Поэтому отчёты записывают эти версии рядом с хешем:
`AuditReport.code_version` (`REACTIFACT_CODE_VERSION`, иначе версия
установленного reactifact), `model_id` (модель настроенного провайдера или имя
класса), `prompt_version` и `metadata` (например, доменный
`policy_version`). Передайте их явно в
`build_report(..., code_version="git:<sha>", model_id=..., prompt_version=...,
metadata={"policy_version": ...})`; в CI/деплое задайте
`REACTIFACT_CODE_VERSION` равным git SHA, чтобы каждый отчёт этого деплоя его
содержал. Контракт самого хеша тоже входит в схему: `AuditReport.hash_algorithm`
(`sha256`), `hash_canonicalization` (`canonical-json-v1`; тег, а не заявление о
полном RFC 8785 JCS) и `hash_scope` (версия контекста, id/тип/версия/хеш
содержимого артефактов, отсортированные связи; без таймстемпов и версий
кода/модели/промпта/политики); все поля рендерятся в Markdown.
`code_version_dirty` записывает, был ли код dirty (`True`/`False`, или `None`
если неизвестно) из `REACTIFACT_CODE_VERSION_DIRTY` или
`build_report(..., code_version_dirty=...)`. `register_canonicalizer(tag, fn)`
регистрирует старый canonicalizer, чтобы отчёт можно было пересчитать по тегу
из него (`hash_canonicalization` / `canonicalization=` у
`data_hash`/`context_hash`/`build_report`), не держа старые ветки в основном
пути; у `canonical-json-v1` есть golden test-вектор в
`tests/fixtures/legacy_canonical_json_v1/` (версионированный header плюс
manifest `file_sha256`/`canonical_sha256`, взаимно-однозначное соответствие
файлов и записей manifest, а путь legacy-модуля читается из manifest, так что
его перенос тоже проверяется хешем; осознанный re-baseline показывает
old→new hashes в diff, а drift падает с обоими hash).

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

Если материализация фиксирует шаг извлечения, в цепочке провенанса
появляются артефакты `SourceCapture` (`add_materialize_doc(..., capture=True)`
или источник, возвращающий `resolve_captured`). `AuditReport.captures`
перечисляет для каждого capture локатор источника, статус, SHA-256 и размер
сырых данных, версию источника, identity/version/config hash extractor'а,
параметры retrieval и флаг архива; `report_to_markdown` добавляет таблицу
**Captures**. `verify_capture_bytes(capture, raw)` сверяет `raw` с
`capture.raw_sha256`; `verify_extraction(capture, raw, artifact_hash=...,
extractor=...)` перезапускает детерминированный extractor и возвращает
`match`, `drift` или `unverifiable` (partial/model/attested честно
непроверяемы, без `verified`). `InMemoryCaptureStore` и `FileCaptureStore`
(`root/<sha[:2]>/<sha>`) архивируют сырые байты вне `Context`, если передан
`capture_store=`. Опциональные `Attestation`-записи несут
`attestor_id`/`key_id`/`nonce`/`subject_sha256`/`output_sha256`/подпись и
проверяются переданным вызывающим verifier'ом; `duplicate_attestation_keys`
помечает аттестации с общим ключом/identity, а
`duplicate_attestation_outputs` — байт-идентичные выходы у разных principals.
`HmacAttestationVerifier(keys, key_id=...)` — встроенный stdlib-адаптер
HMAC-SHA256 (`sign(...)` создаёт ключевую `Attestation`; `verify(...)` проверяет
привязку subject, алгоритм, key id и constant-time подпись), а
`HttpAttestationVerifier(url, ...)` отправляет attestation + subject на
внешний endpoint, ожидающий `{"valid": bool}` (fail-closed при ошибках;
`transport=` принимает `httpx` `MockTransport`). Оба реализуют
`AttestationVerifier`; используйте их вместо ручных callable-verifier'ов.

`CaptureReceipt` отдаёт `attestation_key_collisions` и
`attestation_output_collisions` (для детерминированных extractor'ов совпадение
выходов ожидаемо и не помечается). Это сигналы, а не доказательство
независимости аттесторов, истинности или связи с внешним миром. В capture нет
wall-clock timestamp (`created_at` артефакта несёт время), поэтому capture
сохраняет воспроизводимость `context_hash`. Качество извлечения калибруется
отдельно на замороженных fixture-манифестах; см. [Testing](testing.md).

Когда same-`Context` retry идёт после неоднозначного join, `ReplayDrift`
хранит diff состояния/кандидатов; `allow_drift=True` требует reason/actor и
даёт `mode="fresh_after_drift"`. Перед запуском повтора вызовите
`record_replay_provenance(context, drift)`: `AuditReport.replays` (и таблица
**Replay provenance** в Markdown) покажет, был ли запуск настоящим `replay` или
fresh run с принятым drift, с expected/actual `context_sha256`, actor и reason.

Типизированные артефакты `ExpectationManifest` (кладятся в Context до первого
хода для flow с expectation'ами на нодах) видны в
`AuditReport.expectation_manifests`; `FLAG`-ошибки добавляют типизированные
`ExpectationResult` в `AuditReport.expectation_results`. Оба поля рендерятся в
Markdown-receipt, поэтому аудитор может сравнить записанный результат с
ожиданиями, зафиксированными до исполнения. `QUARANTINE`-ошибки также
добавляют типизированные артефакты `QuarantineMarker`, а явные решения по
waiver'ам появляются как trace-decisions `expectation_waived` /
`expectation_waiver_expired`, тогда как `flow.describe()` перечисляет записи
waiver'ов. `quarantine_queue(context)` перечисляет маркеры, ожидающие явного
`record_quarantine_disposition(...)` (`acknowledged`/`compensated`/`released`/
`expired`); `prune_quarantine(...)` — явный admin-хелпер retention'а,
возвращающий dry-run/actual отчёт с refusals и digest, стирающий возрастные
payload через `Context.erase` + `Tombstone` и сохраняющий маркеры по умолчанию.
Trace-проекция добавляет вкладку **Quarantine queue** в `/hitl` (`/api/quarantine`,
`POST /api/quarantine/disposition`) с фильтрами owner/status/age и действиями
disposition; `QuarantineMarker.owner` берётся из `Expectation.owner`, а
`reactifact quarantine <traces.db>` повторяет очередь для CI (`--fail-on-open`).
Истечение `warn_until` продвигает gate в `error` и выдаёт
validation-notice `expectation_stage_promoted` (с owner/deadline и
активным/истёкшим acknowledgment) даже при отсутствии нарушений;
`flow.describe()` показывает эффективную стадию, owner, канонический
`artifact_type_id` и записи `ExpectationStageAck`. Страница `/contracts`
рендерит секцию **Expectations** с manifest hash, политикой waiver'ов,
эффективными стадиями, owner/deadline, waiver'ами (включая self-renewal
streak/пороги) и подтверждениями; `/api/contracts` отдаёт те же данные в JSON.
Validation JSON содержит `stage_ack_summary`, а contracts JSON —
`expectation_stage_ack_summary` (`total`, `active`, `expired`, `indefinite`,
`active_expiring`), и оба строятся тем же helper'ом, что и счётчики
dashboard: `active = indefinite + active_expiring`,
`total = active + expired`. `active_expiring` означает активные
time-bounded подтверждения (с `expires_at`), а не окно «истекают в ближайшие
7 дней».

Contracts payload'ы используют schema version 2 (`CONTRACT_REPORT_SCHEMA_VERSION
= 2`) и требуют объект `review_view` (`mode`: `live` или `as_of`; эхо `clock`,
`historical`, `as_of`, `generated_at`, опциональный `review_within_seconds`).
`?as_of=...&review_within=7d` для `/contracts`, `/api/contracts` и
`/contracts.md` (или `reactifact contracts --as-of ... --review-within ...`)
рендерит opt-in read-only исторический view с expiring-soon ack id/счётчиком;
все time-derived поля используют один и тот же `as_of`. Старые payload без
`review_view` читаются через `review_view_from_payload(...)` как
`mode="unknown"`/`legacy=True`, никогда не implicit live; `strict=True` явно
отклоняет legacy или неполные payload'ы. UI `/contracts` сохраняет поиск,
view графа (`?q=`, `?view=`) и якоря в URL, даёт **Copy link**, **Snapshot**
(`GET /api/contracts/snapshot`) и **Diff snapshot** (`POST /api/contracts/diff`)
для ревью added/removed/changed wiring, фильтрует/сортирует таблицу
Expectations (`needs attention`, error stage, promoted, expiring soon, owner,
severity/deadline/owner/id), показывает контролы review `as_of`/`review_within`
и ссылку с каждой ноды на `traces?agent=<name>` при включённых cross-links
(standalone contracts router не даёт битых ссылок на traces).

Артефакты `TableSnapshot` (чтения warehouse/table с раздельными `query_sha256`,
`result_sha256`, `snapshot_id`/`as_of` и метаданными окружения) собираются в
`AuditReport.table_snapshots` и рендерятся секцией **Table snapshots** в
Markdown-receipt. `SQLiteWarehouseSource` и `PostgresWarehouseSource` — живые
адаптеры `WarehouseSource` (read-only SQL, метаданные движка/окружения,
snapshot-идентичность Postgres). См. [Testing](testing.md) про `WarehouseSource` capture и
вердикты проверки (`match`, `drift`, `unverifiable`,
`same_extraction_newer_engine`, `environment_drift`).

## Композиция observability-поверхностей

Для кастомных FastAPI-приложений traces, contracts, metrics, online evaluation
и knowledge можно смонтировать одним helper'ом вместо ручной сборки роутеров:

```python
from reactifact.web import create_observability_router

app.include_router(
    create_observability_router(
        traces=trace_store,                 # TraceStore/PostgresStore/path
        contracts=pipeline_or_chat,         # Flow/Application/Chat/ContractReport/groups
        metrics=metrics,                    # опционально
        online_eval=evaluator,              # опционально
        knowledge=(docstore, index, ledger),# опционально
        prefix="/ops",                      # общий префикс
        dependencies=[Depends(auth)],       # общие guards
    )
)
```

`mount_observability(app, ...)` — сокращение для `app.include_router(...)`.
Cross-links traces ↔ contracts включаются автоматически только когда обе
поверхности присутствуют; standalone `create_trace_router`/
`create_contracts_router` по умолчанию ссылок не добавляют (`contracts_url=`/
`traces_url=` включают явно).

### Retention (диск и аудит)

`RetentionPolicy` управляет тем, что store удаляет:

```python
from reactifact.tracing import RetentionPolicy

store = TraceStore(
    "traces.db",
    retention=RetentionPolicy(
        max_runs=5000,            # последние незащищённые запуски
        max_age_days=30,          # TTL, даже внутри max_runs
        keep_failed=True,         # не удалять failed/stopped
        keep_tags=frozenset({"incident", "bad-prompt"}),
    ),
)
```

Автоматический retention применяется при export (амортизированно для больших
лимитов; малые лимиты чистятся на каждом export), а явный `prune()` выполняется
всегда. CLI — ops-путь:

```bash
reactifact traces prune traces.db --keep 5000 --days 30 --dry-run
reactifact traces prune traces.db --keep 5000 --days 30 --keep-failed --keep-tag incident
```

Защищённые запуски (failed, с тегом) не входят в счёт `max_runs`; store может
быть больше лимита — это осознанно.

### Сэмплирование (объём в проде)

`Tracer(sample=...)` применяет tail-sampling до того, как run увидит sink:

```python
from reactifact.tracing import SamplingPolicy, Tracer

tracer = Tracer(
    store=store,
    sample=SamplingPolicy(
        rate=0.01,                       # 1% успешных запусков
        always_on_error=True,            # все failed/stopped — всегда
        always_if=lambda t: t.duration_ms > 3000,
    ),
)
```

Сэмплирование детерминировано по run id: один и тот же запуск стабильно
попадает или не попадает в выборку. `rate=1.0` — dev/test, низкий rate +
`always_on_error` — прод.

### Ревью запусков: теги и заметки

Дашборд — ещё и **поверхность ревью**. Посмотрев трейс, вы помечаете запуск
тегом (`bad-prompt`, `hallucination`, `needs-review`, …) и необязательной
заметкой о том, что не так / что менять. Теги живут в хранилище, а не в
runtime — это аннотации, привязанные к `run_id` *после* факта, поэтому
иммутабельный трейс, который произвёл runtime, никогда не перезаписывается.

- Список показывает фасеты тегов со счётчиками (клик — фильтр), чипы тегов у
  каждого запуска, полнотекстовый поиск (run / session / agent / error),
  сортируемые колонки (клик по заголовку), роллапы токенов и задержек,
  live-переключатель и экспорт JSON по текущему фильтру. Любой фильтр/тег/
  сортировка/страница живут в URL — вид становится **ссылкой**; дайте ему имя, и
  он сохранится как **saved view**. **Live-обновления** идут через SSE
  (`GET /api/events`, JSON-события `run`/`delete`/`tag`/`quarantine` с
  монотонным `cursor` и фильтрами `scope`/`session_id`) с `EventSource` и
  автоматическим fallback на polling; фильтры, скролл и открытые drawer'ы
  сохраняются вместо полной перерисовки; при пагинации или выделенных строках
  показывается баннер **N new trace updates** с явным refresh вместо скачка
  таблицы.
- **Group by** переключает `HITL ladder` (по умолчанию), `flat`, `session`
  (сворачиваемые заголовки групп с агрегатами runs/errors/tokens/duration)
  или `branch tree` (вложенность по `parent_run_id`). Выбор хранится в URL.
- Запуски с HITL группируются в общей таблице трейсов в отдельную обведённую
  группу (`tbody.hitl-group`): при обычной сортировке «новые сверху» первым
  показывается answer-run с зелёным бейджем `HITL answer` и ссылкой
  `resolves #ask`, а исходный ask-run — ниже с отступом и маркером `↳`
  (`HITL ask`, `answered`/`waiting`). Цепочки HITL образуют лесенку
  (терминальный answer → промежуточный → исходный ask); вопрос без ответа
  получает янтарную обводку группы. При сортировке по возрастанию ask идёт
  первым, answer — с отступом ниже. Группировка сохраняет обычные ссылки строк,
  чекбоксы, теги, сортировку и фильтры.
- Страница **sessions** (`/sessions`) группирует запуски по `session_id` с числом
  запусков, суммарной длительностью, токенами и временем последнего и открывает
  связный таймлайн диалога `/sessions/{id}` (у каждого запуска есть ссылка и на
  отфильтрованный список трейсов).
- На странице запуска есть карточка **Review**: добавить/снять теги, каждый — с
  заметкой.
- **Tree ↔ Waterfall**: работа запуска показывается либо по агентам, либо
  иерархическим Gantt-waterfall (`span → step → LLM/tool`) со смещением старта
  и шириной по задержке — сразу видно параллелизм и узкое место по латентности.
  Контролы Waterfall добавляют переходы/подсветку **first error**, **slowest
  span**, **critical path** и zoom (50–300%). Клик по событию causal-chain
  переходит к соответствующему span'у в активном Tree/Waterfall и подсвечивает
  его. На странице запуска также есть **scenario** (экспорт JSON-fixture
  `TraceScenario` с выбором seed-типов, `redact_field` и `max_string_chars`
  через `GET /api/traces/{id}/scenario`) и live-обновления с сохранением
  открытых details/скролла.
- Поиск по трейсу фильтрует спаны/агентов/текст LLM; **copy link**, **copy JSON**
  и raw-**JSON** — в один клик.
- Таблица трейсов остаётся компактной: пустые колонки `workspace`/`tags`
  скрываются, дополнительные настроенные колонки обрезаются с tooltip,
  числовые колонки сжимаются по контенту. Выделите несколько запусков, чтобы
  пакетно пометить/снять теги, экспортировать (JSONL) или удалить.
- Rollup’ы usage/errors: `/api/traces` возвращает `llm_calls`, `tool_calls`,
  `error_count`, `max_span_ms` на запуск; фильтры `agent`, `has_errors`,
  `min_duration_ms`/`max_duration_ms`, `min_tokens`/`max_tokens` и сортировка по
  `tokens`, `errors`, `llm_calls`, `tool_calls`, `max_span_ms`.
- На странице запуска есть свёрнутая по умолчанию карточка **Artifacts** с
  историей артефакта в широком модальном окне (`/api/artifacts/{id}/runs`) и
  действие **Compare** (`/api/traces/{id}/compare?with=…`) с diff
  метрик/агентов/артефактов/LLM/полей; там же есть **compare previous run in
  session**, активный Tree/Waterfall и поиск/quick-filter сохраняются в URL, а
  страница live-обновляется по событиям store.
- Кнопка **Compare selected** в списке (2–8 запусков) открывает `/traces/compare`
  на `GET /api/traces/compare?ids=…&baseline=…`: матрица метрик с delta,
  rollup'ы агентов, попарные diff артефактов/контента и LLM-ответов, выбор
  baseline в URL и указатель на **first divergence** (outcome → metrics →
  agents → artifacts → LLM calls).
- `manage tags` переименовывает, перекрашивает или удаляет тег во всех запусках.

```text
GET    /api/traces?tag=bad-prompt&tag=review&tag_mode=all&q=refund&sort=tokens&has_errors=true
GET    /api/tags                       # фасеты: name, color, count
POST   /api/traces/{id}/tags           # {tag, note}
DELETE /api/traces/{id}/tags/{tag}
POST   /api/traces/tags                # пакетно: {run_ids, tag, note}
POST   /api/traces/tags/remove         # пакетно: {run_ids, tag}
POST   /api/traces/delete              # пакетно: {run_ids}
PATCH  /api/tags/{name}                # {new_name, color}
DELETE /api/tags/{name}
GET    /api/events                    # SSE live-изменения (?scope=&session_id=)
GET    /api/traces/export              # по фильтру или ?ids=...; format=json|jsonl
GET    /api/traces/compare?ids=a&ids=b&baseline=a  # multi-run compare (2–8)
GET    /api/traces/{id}/scenario     # TraceScenario JSON (seed_type/redact_field/max_string_chars)
GET    /api/traces/{id}/compare?with={other}
GET    /api/artifacts/{id}/runs        # запуски и вхождения одного артефакта
GET    /api/sessions                   # запуски по сессиям, с агрегатами
GET    /api/sessions/{id}/runs         # хронологические запуски одной сессии
GET    /api/sessions/{id}/timeline     # ?include_artifacts=false&include_spans=false для лёгкого ответа
GET    /api/hitl                       # question-centric HITL-леджер
GET    /api/quarantine                 # очередь quarantine (owner/status/age-фильтры)
POST   /api/quarantine/disposition     # {marker_id, disposition, actor, reason, note, scope, session_id}
```

Оба бэкенда реализуют один и тот же annotation API: SQLite держит таблицы
`tags`/`run_tags` (создаются и мигрируют автоматически), Postgres зеркалит их
как `TEXT`/`TIMESTAMPTZ` с каскадным удалением. Направьте `create_trace_router`
на любой из них — ревью-воркфлоу ведёт себя одинаково.

### Настраиваемые колонки из артефактов

Можно добавить в таблицу трейсов колонки со значениями из артефактов запуска —
например, вопрос пользователя и финальный ответ:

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

`TraceColumn` задаёт имя колонки и источник значения: спан какого `agent`,
тип артефакта `type` (класс или его имя), `direction` (`read` / `write` /
`any`) и точечный путь `field` внутрь данных артефакта. Шаг по списку берёт
первый элемент, если не указан явный индекс: `sources.title` = `sources[0].title`,
`sources.1.title` — второй. Если совпадений несколько, `index` по умолчанию —
последний. Отсутствующий артефакт, значение по умолчанию `—` или обрезанный
лимитом JSON — всё падает в `default`.

Фильтры композируются:

- `agents=("route", ...)` / `exclude_agents=(...)` (и legacy `agent=`) выбирают
  спаны по агенту;
- `event_artifact=True` оставляет только артефакт, который запустил спан
  (`span.event_artifact_id`) — полезно, если memory-узел читает старые
  `Question` из предыдущих ходов;
- `op_types=("create", "update")` ограничивает операции; `delete`-tombstone и
  пустые write-payload'ы по умолчанию не затирают предыдущее значение.

`scope="session"` решает колонку **на момент** run'а строки: берёт все run'ы
сессии до него включительно (в хронологическом порядке), а не только текущий.
Порядок reads разворачивается, поэтому триггерный артефакт (записанный первым)
считается самым свежим, и `index=-1` (по умолчанию) = «последний на этот
момент». Чат — это много ходов, а HITL-уточнение делит один обмен на два run'а
(ход-вопрос и ход-resume).

Для HITL answer-run используйте relation-aware scope, чтобы взять значение из
ask-run:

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

`related_run` идёт по `resumed_question_ids` к run'у, который задал вопрос, и
берёт его спаны (с откатом на собственный run, если resume-связи нет) — так
`Question` виден и на ask-, и на answer-строке. Обратное направление,
`follow="answered_question"`, ведёт от ask-run к ответившему run'у — например,
для колонки "User reply" с `PendingQuestion.resolution`, видимой на обеих
строках.

Для чат-таблицы `chat_columns()` собирает готовые timeline-колонки на базе
`build_session_timeline` без ручного подбора фильтров:

```python
from reactifact.tracing import chat_columns

create_trace_router(
    store,
    columns=chat_columns(),  # User message, Assistant message, HITL question, HITL answer
)
```

`chat_columns(only=("user_message", "hitl_question"), labels={...})` выбирает или
переименовывает пресеты.

Колонки считаются на сервере для каждого запуска и приходят в каждом элементе
`/api/traces` как `fields` (`GET /api/columns` отдаёт список label'ов). Дашборд
рисует их в списке (**выбор колонок**, видимость хранится в браузере) и, на
странице запуска, карточкой **Fields** — так вопрос/ответ (и HITL-уточнение,
например колонка `PendingQuestion`) видны и при открытии run'а, а не только в
списке.
Значения берутся из JSON, сохранённого со спаном, и обрезаются
`TraceLimits(max_data_chars=…)` на трейсере (по умолчанию 1500 символов;
`None` — без обрезки): поднимите лимит, если нужно достать глубокое/большое поле.

Примеры `devops` и `repair` это подключают (`Question` + `Answer`, а второй ещё
`Stage` + pending-HITL `Pending`); `devops` использует `related_run`, поэтому
HITL `Question` остаётся виден и на resumed answer-строке.

### Несколько trace-дашбордов в одном приложении

Список `columns` у роутера общий для всей таблицы. Если у чата и MCP разная
форма артефактов, смонтируйте несколько trace-роутеров над одним store — у
каждого свой prefix, `scope`, `columns` и `dashboard_id`:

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

Разные prefix исключают конфликт маршрутов; `scope` ограничивает дашборд
своими запусками; `dashboard_id` разделяет браузерные настройки видимости
колонок и сохранённых views, чтобы дашборды не перетирали друг друга. Store
(и его теги) общий; для общего admin-дашборда можно не задавать `scope`.
Запускаемый пример чата и MCP с такой схемой — `chat_mcp`.

### Langfuse и Postgres как дополнительные приёмники

Трейс можно отправлять в несколько мест сразу через `CompositeTracer`, передаваемый
в `Runtime`. `Tracer` — тонкий: `on_turn_begin` → `on_span` → `on_turn_end`
(I/O выполняет только `on_turn_end`; приёмники экспортируют асинхронно).

```python
from reactifact import Application
from reactifact.tracing import LangfuseTracer, PostgresStore, Tracer, TraceStore

runtime = flow.compile().runtime(
    ctx,
    tracer=[
        Tracer(store=TraceStore("traces.db")),          # локальный дашборд
        LangfuseTracer(public_key="...", private_key="...",
                       host="https://cloud.langfuse.com"),
        Tracer(store=PostgresStore(dsn="postgresql://…")),  # требуется extra pg
    ],
)
```

Трейсы доставляются один раз в конце хода (семантика доставки-один-раз); трейсер
Langfuse мапит суммарные чтения/записи в `input`/`output`, чтобы таймлайн читался
в их UI; каждый отработавший шаг становится дочерней observation, так что
waterfall показывает шаги `Consume → нода`. SQLite `TraceStore` остаётся одним
из источников для веб-дашборда; Postgres зеркалирует ту же схему `runs`/`spans`.

Таблицы Postgres по умолчанию живут в схеме **`reactifact`** (`runs`, `spans`,
`tags`, `run_tags`, `hitl_questions`) и создаются по требованию. Передайте
`schema="public"` или `schema=None`, чтобы оставить legacy-таблицы без
квалификации/search_path, либо другое простое имя. Если в текущей схеме
соединения есть legacy-таблицы, а целевая схема `reactifact` пуста, инициализация
бросает понятную ошибку вместо молчаливых пустых таблиц — перенесите их через
`ALTER TABLE public.<table> SET SCHEMA reactifact` (или укажите `schema="public"`).

И `TraceStore`, и `PostgresStore` реализуют `TraceReader` (async `query`/`get`),
поэтому `create_trace_router` работает и с теми, и с другими: укажите дашборду
`PostgresStore(dsn)` — и он покажет трейсы из Postgres без локального
SQLite-файла.

Для Postgres-store с множеством одновременных сессий соединения пулятся на
event loop (`max_connections=`, по умолчанию 4), вставка спанов идёт пакетно
через `executemany`, а автоматическая чистка retention амортизирована.
`PostgresPool` (`reactifact.postgres`) — общий async-пул: передайте `pool=` в
`PostgresStore`/`PostgreSQLKVBackend`, чтобы трейсы, сессии и свои запросы
делили один ограниченный набор соединений; закрытие заимствующего store'а не
закрывает пул (владелец вызывает `await pool.aclose()`).
`pool.ping()`/`store.ping()` — health-check `SELECT 1`; пулы и lifecycle-
методы привязаны к event loop. Чтобы I/O приёмника не тормозил ход, включите
фоновый экспорт:

```python
from reactifact.tracing import PostgresStore, Tracer

store = PostgresStore(dsn="postgresql://…", max_connections=8)
tracer = Tracer(
    store=store,
    background=True,
    background_workers=4,
    background_batch_size=32,   # воркер забирает до N трейсов на один commit
)
# ... await tracer.flush() / await tracer.aclose() на завершении
# ... await store.aclose() освобождает пул соединений
# tracer.background_stats -> queued/enqueued/exported/failed/dropped
```

`RunConfig(traces=store, trace_background=True)` (или `traces=True`) применяет
тот же флаг к трейсеру, который строит фреймворк; `Application.aclose()` и
`Chat.aclose()` автоматически сбрасывают очередь трейсов. Очередь ограничена
(`background_queue_size=`, по умолчанию 1024) и при переполнении отбрасывает
трейс с warning; синхронный экспорт остаётся дефолтом для скриптов/тестов,
читающих трейс сразу после запуска (`tracer.background_stats` показывает
счётчики очереди/доставки). Батчевый экспорт использует `export_many`, если
приёмник его предоставляет (`PostgresStore`/`TraceStore`), с откатом на
поштучный экспорт при ошибке батча. Для длинных трейсов объём ограничивает
`TraceLimits`.

Дашборд читает пачками через `get_many`: timeline сессии и экспорт получают
запуски, спаны и аннотации bulk-запросами (`ANY(%s)` в Postgres) вместо `get`
на каждый запуск; извлечение колонок Postgres батчит запросы спанов на
страницу/сессию.

### `OTLPTracer`: любой OTLP/HTTP-коллектор

`LangfuseTracer` привязан к Langfuse (собственное пространство атрибутов
`langfuse.*`). `OTLPTracer` экспортирует тот же запуск как вендор-нейтральные
спаны — только атрибуты GenAI semantic conventions (`gen_ai.*`, плюс
пространство `reactifact.*` для reads/writes/provenance) — в любой
OTLP/HTTP-коллектор: Jaeger, Tempo, Honeycomb, Datadog Agent, локальный
`otel-collector`, ...

```python
from reactifact import Application
from reactifact.tracing import OTLPTracer

runtime = flow.compile().runtime(
    ctx,
    tracer=OTLPTracer(endpoint="http://localhost:4318/v1/traces"),
)
```

Без зависимости от `opentelemetry-sdk` — как и `LangfuseTracer`, он
отправляет OTLP/HTTP JSON-payload напрямую через `httpx` (уже core-зависимость),
поэтому не требует установки дополнительного extra. Передайте `headers=` для
коллектора, требующего авторизацию.

**LangSmith** принимает OTLP и маппит конвенции `gen_ai.*`:

```python
OTLPTracer(
    endpoint="https://api.smith.langchain.com/otel/v1/traces",
    headers={
        "x-api-key": os.environ["LANGSMITH_API_KEY"],
        "Langsmith-Project": "my-project",   # опционально (по умолчанию "default")
    },
)
```

Self-hosted LangSmith: `https://<your-host>/api/v1/otel/v1/traces` с теми же
заголовками.

**SigNoz** принимает OTLP/HTTP напрямую — self-hosted без ключа:

```python
# self-hosted
OTLPTracer(endpoint="http://<signoz-host>:4318/v1/traces")
# SigNoz Cloud
OTLPTracer(
    endpoint="https://ingest.<region>.signoz.cloud:443/v1/traces",
    headers={"signoz-ingestion-key": os.environ["SIGNOZ_INGESTION_KEY"]},
)
```

То же работает с Jaeger, Tempo, Honeycomb, Datadog и локальным
`otel-collector`. Чтобы разослать в несколько бэкендов сразу — или
редактировать данные на самом коллекторе — направьте `endpoint` на
OpenTelemetry Collector; `RuntimeResources.redactor` уже вырезает текст трейсов
до выхода из процесса.

## Метрики (Prometheus)

Трейсы отвечают «что было в *этом* прогоне»; метрики — «как дела у прогонов в
целом», это то, по чему строят алерты. `reactifact.metrics` не тянет
зависимостей сверх ядра: in-process коллектор, `Tracer`, который его заполняет,
и `/metrics`-роутер.

```python
from reactifact import Application
from reactifact.metrics import Metrics, MetricsTracer, create_metrics_router

metrics = Metrics()
runtime = flow.compile().runtime(ctx, tracer=MetricsTracer(metrics))
app.include_router(create_metrics_router(metrics))   # GET /metrics
```

На каждый завершённый ход записывается: `reactifact_runs_total{outcome}`,
`reactifact_budget_exceeded_total{outcome}`, `reactifact_agent_runs_total{
agent,status}`, `reactifact_agent_latency_seconds{agent}`,
`reactifact_llm_calls_total{provider,model,agent}`,
`reactifact_llm_tokens_total{kind,provider,model}`,
`reactifact_llm_errors_total{provider,model}`,
`reactifact_decisions_total{code}`, `reactifact_invocations_total{event}`
(claimed/replayed/stale_reclaimed/conflict/completed/fenced_out),
`reactifact_tool_calls_total{tool,status}`,
`reactifact_tool_errors_total{tool}`,
`reactifact_tool_latency_seconds{tool}` и — при
`MetricsTracer(metrics, pricer=…)` — `reactifact_llm_cost_total{provider,model}`.

Прямо из reads/writes/edges спана получаются **околодоменные** счётчики без кода
приложения — `reactifact_artifacts_written_total{type,op}`,
`reactifact_artifacts_read_total{type}`, `reactifact_relations_total{relation}` —
то есть какие бы типы артефактов и связи приложение ни использовало (напр.
пара `Answer`/`Evidence` и `supported_by`), они появляются сами.

Для сигналов приложения (маршрут, отказ, источник) пишите их из шага через
`RuntimeResources.metrics` — это no-op sink, пока не сконфигурирован, поэтому
проверять на `None` не нужно:

```python
from reactifact import Application
metrics = Metrics()
runtime = flow.compile().runtime(
    Context(resources=RuntimeResources(metrics=metrics)),
    tracer=MetricsTracer(metrics),
)

# внутри шага, в точке решения:
context.resources.metrics.increment("route_total", route=route)
context.resources.metrics.observe("docs_found", len(docs), source=source)
```

`Metrics.render()` выдаёт Prometheus text exposition напрямую (без
`prometheus_client`), поэтому `create_metrics_router` просто отдаёт его;
`MetricsTracer` также композируется с приёмниками
(`tracer=[Tracer(store=TraceStore(…)), MetricsTracer(metrics)]`). Как и в трейсах, спаны эмитят только
**меняющие состояние** агенты, поэтому settle-поколение не считается.

## Модель эмиссии

- Спаны эмитят только **меняющие состояние** агенты (чистый read/verify-шаг
  ничего не эмитит — меньше шума).
- Один `Tracer` на `CompositeTracer`: отдавайте один композит нескольким приёмникам.
- `on_turn_end` — единая точка доставки: новый `astream`/`arun` продвигает id
  запуска (повтор считается новым запуском), и трейс каждого хода финализируется
  один раз.

### Live-хуки жизненного цикла

Готовый `RunTrace` — источник истины, но UI часто нужно показывать работу *пока
она идёт*. У `Tracer` есть необязательные sync-хуки (best-effort):

```python
class LiveTracer(Tracer):
    def on_agent_start(self, agent, event, reads): ...
    def on_agent_retry(self, agent, attempt, error): ...
    def on_tool_start(self, tool, args): ...   # args отредактирован или None
    def on_tool_end(self, run): ...             # ToolRun
    def on_commit(self, commit): ...            # после применения patch
```

Они вызываются рядом с `on_turn_begin`/`on_span`/`on_turn_end`. Держите их
неблокирующими (положите в bounded queue, I/O — отдельно): исключение в хуке
логируется и проглатывается, наблюдаемость не должна ронять запуск.

### Streaming-вызовы LLM

`RecordingLLM` записывает и `complete()`, и `stream()`. Streamed-вызов
записывается **один раз**, после конца (или закрытия) потока: склеенный текст,
терминальный usage и ошибка; ответ клипается до `TraceLimits.max_data_chars`
(по умолчанию 1500). Оверхед на чанк — один async-generator frame, без записи на каждый токен.

### Типизированные события (`astream_events`)

`Runtime.astream()` — legacy-поток статусов (`ProgressEvent`: run start, текст
статуса, run end). Для живого UI/Studio используйте `astream_events`: он отдаёт
типизированные `RunEvent` и выбирает нужное через режимы:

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

| режим | события |
| --- | --- |
| `custom` | `CustomEvent` — `Context.announce(...)` |
| `updates` | `ArtifactWrite` после каждого закоммиченного patch |
| `values` | `Values` — дифф контекста после коммита |
| `debug` | `GenerationStart`, `AgentStart`, `AgentRetry`, `AgentEnd`, `ToolStart`, `ToolEnd` |
| `messages` | `LLMDelta`-чанки (streamed, или один финальный delta для `complete()`) |

`RunStart`, `RunEnd` и `RunFailed` эмитятся всегда; упавший run отдаёт
`RunFailed` и затем пробрасывает исходное исключение. События best-effort:
внутренняя очередь ограничена и дропает самый старый элемент, а не
back-pressure’ит runtime.

### Scope и metadata запуска

Общий trace store может обслуживать несколько workspace. Проставляйте scope на
runtime или на запрос:

```python
Runtime(..., trace_scope="workspace-42")
# или на ход:
await runtime.arun(request={
    "workspace_id": "workspace-42",
    "trace_metadata": {"user_id": "u1", "agent_version": "v3"},
})
```

`RunTrace.scope` и `RunTrace.metadata` сохраняются вместе с запуском;
`store.query(scope="workspace-42")` и `store.sessions(scope=...)` фильтруют по
нему (в API дашборда — `?scope=`). `trace_scope` побеждает
`request["workspace_id"]`.

Если одно приложение — это один workspace, scope задаётся один раз:

```python
app = Application(
    pipeline,
    config=RunConfig(workspace_id="research", traces=shared_store),
)
```

`Application`/`Chat` проставляют `workspace_id` на каждый запуск. Несколько
таких приложений монтируются через
`create_workspace_app([...], traces=shared_store)`: каждому достаётся
`create_trace_router(store, scope=workspace_id)`, поэтому чужие trace id дают
404, а общий store всё ещё может обслуживать необязательный unscoped
`/admin/traces`. У `TraceStore`/`PostgresStore` есть `scopes()`,
`scope_stats()` и `prune(scope=...)` для retention по workspace; путь/`True`
в `traces=` принадлежит приложению, а переданный инстанс заимствуется и
закрывается композиционным корнем.

## Логи

reactifact пишет структурные **коррелированные** логи в пространстве логгеров
`reactifact.*` и молчит, пока его не включат (библиотека не настраивает корневой
логгер):

```python
import sys

from reactifact import configure_logging

configure_logging()               # INFO, человекочитаемо, в stderr
configure_logging(json=True)      # по одному JSON-объекту на строку
configure_logging(level="DEBUG", stream=sys.stderr)
```

Внутри хода записи несут `run_id` и `session_id`; `generation` обновляется по
мере генераций, `agent` добавляется на время выполнения агента, а `request_id`
попадает в контекст, если передан в `runtime.arun(request={"request_id": …})`
(HTTP-роуты pipeline/chat подставляют его из `X-Request-ID` / middleware).
Свои поля добавляйте через `bind(...)`:

```python
from reactifact import bind, get_logger

log = get_logger(__name__)

with bind(tenant="acme", user="bob"):
    log.info("handling request")
```

`get_logger(__name__)` оставляет имена фреймворка под `reactifact.*`, а имена
приложения отображает в `reactifact.app.<name>`, поэтому логи приложения
используют настроенные handler, formatter и корреляционный контекст. Уровни:
`run started` / `run finished` и `action dispatched` — `INFO`; завершение
генерации и агента — `DEBUG`, а упавший агент или неудачный dispatch —
`WARNING`. Логи — это **метаданные**: данные артефактов и содержимое промптов в
них не попадают. Логи не проходят через `Redactor`; не кладите секреты в
сообщения и extras. Логи дополняют трейсинг: `RunTrace` — durable-аудит
прогона, а эти логи оператор смотрит в реальном времени.

## Трассировка никогда не роняет запуск

Наблюдаемость **best-effort по контракту**. Недоступный приёмник (Langfuse лёг,
Postgres отказывает в соединении), падающий колбэк кастомного `Tracer` или
битый payload трейса перехватывается, логируется предупреждением и
пропускается — бизнес-запуск завершается нормально, а следующий ход
трассируется как обычно. Если настроено несколько приёмников или трейсеров,
падение одного никогда не мешает остальным получить трейс. Потеря
наблюдаемости не должна означать потерю запуска, который она лишь
обслуживала.

## Редактирование чувствительных данных

Трейсы покидают процесс (SQLite, Postgres, Langfuse, дашборд); рабочий
`Context` — и, при сохранении сессии, возобновляемый диалог — нет. Укажите
`redactor=` на `RuntimeResources`, чтобы вычищать текст, который *уходит*:
`data` артефактов, `messages`/`response` LLM-вызовов и `error` спанов/LLM.
Живое состояние и сохранённые сессии **намеренно не** редактируются —
маскировка рабочей копии сломала бы диалог, который должен возобновляться.
Структурные логи тоже не проходят через `Redactor`; см. раздел «Логи» выше.

```python
from reactifact import RuntimeResources
from reactifact.redaction import RegexRedactor

resources = RuntimeResources(llm=from_env(), redactor=RegexRedactor())
```

Встроенный `RegexRedactor` намеренно консервативен — email, US SSN, IBAN,
`Bearer`-токены и api-ключи вида `sk-…` — чтобы никогда не замаскировать
законную финансовую цифру; передавайте `patterns=[(name, regex), …]` для своих
форматов (карты, телефоны, …). Подойдёт любой объект с методом
`redact(text: str) -> str`, так что PII-сервис подключается без наследования.
`None` (по умолчанию) оставляет трейсы байт-в-байт как раньше.

Наблюдения тулов — это *не* текст трейса: они уходят обратно в промпт модели.
Если инструменты могут вернуть секреты, передайте `redact_tool_outputs=True`
в `reactifact.tools.ToolLoop` (или deprecated `recipes.run_tool_loop`): тот же
`resources.redactor` применяется до того, как наблюдение попадёт в LLM и в
`ToolLoopResult.observations`.

## События прогресса (реактивность UI)

Для анимированных строк «Думаю… / Составляю план… / Считаю смету…» инжектируйте
в шаг `progress: Progress` и вызывайте его:

```python
async def run(self, question: Artifact[Question], progress: Progress) -> Evidence:
    progress("Ищу в документации…")
    ...
```

`Progress` — тонкая обёртка над `Context.announce(message, kind=..., **payload)`:
оба публикуют `ProgressEvent` на `EventHub`, который runtime отдаёт в SSE-поток.
`Context.announce` остаётся для кода, у которого уже есть `Context` (серверы,
диспетчеры, рецепты); шагу, которому нужно только объявить статус, лучше
принимать `Progress`, а не весь `Context`.

`kind` — обычно константа `ProgressKind`: `STATUS` (прогресс приложения),
`AGENT` (внутренний для фреймворка), `TOOL` (жизненный цикл инструмента), плюс
`RUN_START`/`RUN_END` самого runtime; собственный строковый kind приложения тоже
работает. Производители инструментов (`ToolUse`, `ToolUseHITL`, `ToolLoop`)
шлют `TOOL` с `phase` (`start`/`end`), `tool`, `ok` и `latency_ms` в `data`,
поэтому UI рисует шаг на вызов без разбора сообщений:

```python
async for event in runtime.astream():
    if event.kind == "tool":
        yield sse("tool", {"message": event.message, "data": event.data})
    elif event.kind == "status":
        yield sse("status", {"message": event.message, "data": event.data})
```

`Chat` переводит тот же раскол в `ChatEventKind.TOOL`, сохраняет `event.data` в
`ChatEvent.data`, а `reactifact.web.create_sse_response(events, …)` оборачивает
поток `SSEEvent` в keep-alive комментарии `: ping`, один `error`-кадр при падении
продюсера и терминальный `done`. Обработка нового кадра и SSE-дефолтов на
клиенте — в [гайде миграции 0.38](migration-0.38.md).

`announce` — не лог, а *первоклассный канал UI*, который web-демо потребляют
буквально.
