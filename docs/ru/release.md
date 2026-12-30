# Релиз-менеджмент

Как режется, собирается, проверяется и публикуется версия `reactifact`.

## Версионирование

- [SemVer](https://semver.org/); пре-релизы помечаются `rc` (например,
  `0.20.0rc1`), для стабильного релиза `rc` убирается (`0.20.0`).
- Версия живёт в **одном месте**: `pyproject.toml` → `[project] version`.
  `reactifact.__version__` читает метаданные установленного дистрибутива;
  совпадение проверяет `tests/test_version.py`.

## Правило чейджлога

Каждое видимое пользователю изменение попадает в `CHANGELOG.md` (Keep a
Changelog). При бампе версии:

1. перенесите незакрытые пункты под новый заголовок `## [X.Y.Z] — <дата>`;
2. сгруппируйте `Added` / `Changed` / `Removed` (в т.ч. устаревшее);
3. все ломающие изменения выносите под заголовок `### Breaking`, даже в `rc`.

## Обновление между версиями

Для 0.46.0 есть [migration-гайд](migration-0.46.md); для 0.40.0 есть [migration-гайд](migration-0.40.md); для 0.38.0 — [свой](migration-0.38.md); для 0.33.0 — [свой](migration-0.33.md); для 0.31.0 — [свой](migration-0.31.md); для 0.30.0 — [свой](migration-0.30.md); для 0.25.0 — [свой](migration-0.25.md); для 0.24.0 — [свой](migration-0.24.md); для 0.23.0 — [свой](migration-0.23.md); для 0.20.0 — [свой](migration-0.20.md). Источник истины
о том, что изменилось, — `CHANGELOG.md`; ломающие изменения помечены по правилу
выше. Несколько изменений, о которых стоит знать при переходе (см. также
[migrating.md](migrating.md) для переноса с других фреймворков):

- **0.47.0** — аддитивная операционная линия: мост `ToolPolicy` → HITL
  (`approve` → approval-вопрос, `deny` → заблокированное observation, `allow` →
  выполнение, каждая проверка в trace); contracts schema v2 с `review_view` и
  историческими `as_of`/`review_within`; явные quarantine-dispositions, проброс
  owner, ограниченный retention и очередь Quarantine в trace-store
  (`/hitl?tab=quarantine`, `/api/quarantine`, `reactifact quarantine`);
  бизнес-ключевой `EffectLedger`/`PostgresEffectLedger` с миграциями и
  `LedgerOutboxDispatcher`; захват warehouse `TableSnapshot`; token-aware
  компакция контекста/истории (`add_token_budget_compactor`,
  `TokenBudgetHistoryCompactor`, `ChatMemory(max_tokens=...)`,
  `ObservationStoreCompactor(max_tokens=...)`); общий `PostgresPool` и
  real-PG conformance; удобства trace-to-test (фильтры/редакция seed'ов,
  `written_types`, golden-verify, флаги CLI); HMAC/HTTP-верификаторы
  аттестаций; `JSONSource`/`SQLiteSource` и живые SQLite/PostgreSQL
  warehouse-адаптеры; `ToolPacing` с рейт-лимитами/circuit breaker'ами;
  provider-aware token-счётчики (`reactifact.token_counters`); live
  SSE-обновления трейсов, multi-run compare и группировка списка; sugar
  `flow.chain`/`flow.fanout` (`FlowStage.chain`/`fanout`) для типизированной
  проводки;
  trace/contracts P0 polish и композиция `create_observability_router`.
  Аддитивно: без breaking-изменений.
- **0.46.0** — provider parity и надёжность tooling'а: native tool calling для
  Anthropic/Gemini, reasoning/thinking отдельно в `LLMResponse.reasoning`/
  `LLMCall.reasoning`, structured output через forced-tool Anthropic и
  `responseSchema` Gemini; типизированные события `ToolLoop` (`ToolLoopEvent`,
  `ReasoningDelta`, per-run `on_event=`/`iter_events`,
  `ToolUse(on_typed_event=...)`); рецепт `ObservationStore`;
  `TraceScenario`/`scenario_from_trace` (trace-to-test) и
  `reactifact scenario --from-trace`; lifecycle `MCPClient`
  (prefix/refresh/attach/ресурсы/промпты), трассировка серверных MCP-вызовов
  (`MCPTraceConfig`/`McpToolCall`, отдельный trace на вызов инструмента) и
  `tool_policy=` (`DefaultToolPolicy`, `ToolPolicyDecision`, audit-решения);
  несколько trace-дашбордов над одним store с раздельными UI-настройками через
  `dashboard_id=`. Добавлены
  extraction receipts и калибровка (`SourceCapture`/`CaptureStore`,
  `verify_extraction`, `Attestation`, `FixtureManifest`/`calibrate_extractor`),
  join ambiguity guards (`AmbiguousJoinError`/`LatestBy`/replay provenance),
  поля audit-отчёта hash scope/canonicalization/dirty-version, типизированные
  pre-commit expectation'ы нод (`Expectation`/`ExpectationManifest`, enum-операции/
  действия, BLOCK/FLAG и поля receipt), общий lifecycle-enum `ApprovalState` и
  усиленный support-пример (business-key idempotency, decision-bound HITL,
  строгая numeric-валидация ответа, pre-committed expectations и audit receipt
  в CLI и `/api/support/receipt/{session_id}`). PostgreSQL-хранилища по умолчанию используют схему
  `reactifact` с проверкой legacy-таблиц. Breaking: `ToolLoop.on_event`
  принимает типизированные события, а существующие таблицы Postgres в `public`
  нужно либо открыть через `schema="public"`, либо перенести в `reactifact` —
  см. [гайд миграции 0.46](migration-0.46.md).

- **0.45.0** — streaming native tool calls (`LLMResponseChunk.tool_calls`,
  `OpenAICompatProvider.stream`, `native_stream`/аккумуляторы, trace streamed
  tool calls) и class-first core-loop `ToolLoop` в `reactifact/tools/loop/`
  (экспорт из `reactifact.tools`) с переопределяемыми методами-хуками
  (`on_event`, `on_tool_result`, `guard_tool`, `compact_history`, ...).
  `run_tool_loop(...)` остаётся в `reactifact.recipes` deprecated-обёрткой
  совместимости с `DeprecationWarning`. Немедленного удаления нет; ломающее
  удаление — после migration-окна.

- **0.44.1** — превышение token/cost-бюджета теперь коммитит завершившееся
  поколение и сохраняет его spans/LLM-вызовы в trace вместо их потери;
  decision `outcome` содержит usage и лимиты. Без breaking-изменений.

- **0.44.0** — каталог инструментов и выборочная ленивая загрузка
  (`ToolCatalog`, `load_tools(group_id, tool_names=...)`),
  `search_tools`/`invoke_tool` с хуками `resolver`/`ranker`/`formatter` и
  реальным именем target-инструмента в наблюдениях/трейсах, metadata полей
  `Tool`, JSON Schema-валидация без зависимостей с `BAD_ARGS` и
  `tool_selector`/`ToolFilter` на каждом раунде в `run_tool_loop`/`ToolUse`.
  Без breaking-изменений.

- **0.43.0** — компактное модельное представление инструментов
  (`ToolOutput.llm_text`/`llm_data`, `compact_for_model`, лимиты наблюдений на
  tool), сворачивание старых tool-наблюдений и события в `run_tool_loop`,
  metadata видимости/конкурентности tool, отложенные группы инструментов в
  `run_tool_loop`/native `ToolUse`, `Transcript.history`, а также rollup’ы и
  фильтры аналитики трейсов, историю артефактов и сравнение run’ов в API/UI,
  облегчённый timeline сессий и bulk delete/export. Без breaking-изменений.

- **0.42.2** — HITL-карточка на странице trace ограничена текущим run'ом, а
  span/commit reads записывают только реально выбранные артефакты — один запуск
  больше не показывает и не хранит все исторические прочитанные
  `PendingQuestion`. Ломающих изменений нет.

- **0.42.1** — колонки таблицы трейсов: защита от tombstone/пустых записей,
  фильтры по нескольким агентам, `event_artifact=True`, HITL-переходы
  `related_run` (`resumed_question` / `answered_question`) и timeline-пресеты
  `chat_columns()`. Ломающих изменений нет.

- **0.42.0** — HITL-наблюдаемость и hardening: явные связи run'ов для
  `PendingQuestion` (ask/answer), леджер `hitl_questions`, HITL inbox и
  группировка runs «answer над ask», плюс опциональный sandbox-слой и
  переиспользуемый contract-suite индексов знаний. Без breaking-изменений.

- **0.41.0** — типизированные `Flow`-графы и stages заменяют legacy-слой
  `Group`/`Step`/`Pipeline`, вместе с hardening'ом storage/durability,
  провайдеров и контрактов/трейсов.

- **0.40.0** — консолидация API и последний запланированный breaking-релиз.
  Compatibility-алиасы `Agent`, `ToolUseAgent`, `HITLToolAgent`,
  `normalize_agents`, `pipeline_agents`, `FromKey`, `Pipeline.add`,
  `Daemon.runner`, `Step.read_specs` и
  `Artifact.at/history/diff/get_all_versions` удалены вместе с пакетом
  `reactifact.agent` и алиасами `agents=`/`schedule()`. См.
  [migration-гайд 0.40](migration-0.40.md).

- **0.38.0** — в чат-протоколе появился кадр `tool` (вызовы инструментов
  переехали с внутреннего `agent`), `create_chat_router` по умолчанию шлёт
  keep-alive комментарии `: ping` и кадр `error`, а `ChatEventKind` стал
  строковым enum. Чек-лист клиента и отключалки — в
  [гайде миграции 0.38](migration-0.38.md).

- **0.35.0** — breaking-очистка authoring API: `Step.on`/`Pipeline.agent(...)`
  удалены, `Group(on=...)`/`StepReaction` владеют wake-контрактом,
  `Select.when` получает `Artifact`, контракты используют `groups=`. См.
  [гайд миграции 0.35](migration-0.35.md); шаблоны и провайдеры используют
  `LLMSpec`/`EmbeddingSpec`.

- **0.34.0** — additive-релиз авторинга/DX: `Select.by_fields`,
  idempotent-реакции `Select[T].idempotent`, `ToolUseAgent(follow_steps=...)`,
  публичные resource-factory типы, типизированный `TurnContext` assistant и
  workspace-scoped applications/traces. Без migration-гайда и breaking changes.
- **0.33.1** — патч упаковки: favicon для traces теперь попадает в wheel,
  поэтому `/traces/assets/favicon.svg` работает в установленном пакете.

- **0.33.0** — очистка модели авторинга: `Agent` — единственная группа и
  обязательный `consumes`; `Step.on` (с `Select[T]`/`Join`) объявляет реакцию
  шага, типизированные параметры — reads, а `Step[T]`/`Latest[T]` удалены.
  `Select`/`SelectSpec` заменяют старую поверхность `Read`, `ScenarioLab` принимает `Application`, а
  `ToolUseAgent`/`HITLToolAgent` — канонические имена tool-loop'ов. См.
  [гайд 0.33](migration-0.33.md).

- **0.32.0** — типизированный keyed DI (`ResourceKey` + `FromKey`), ошибки
  обязательных сервисов, staged event draining и `post_turn`, id/cleanup у
  `TurnContextStep`, resource-aware валидация со staged-диагностикой и
  provider-only `native_complete`. Memory-callback'и теперь получают
  `RuntimeResources`. См. [migration-гайд 0.32](migration-0.32.md).

- **0.31.0** — аддитивные улучшения авторского слоя: `Read.describe()`/
  `ReadSpec` и декларативные деревья `Condition`, enum-ключи в
  `Pipeline.branch`, стабильные id `ToolAnswer` и `on_event` у `ToolUse`,
  дополнения `TurnContext`, `CleanupPlan` и `Chat.session()` с read-only
  `SessionView`. Контракты теперь отдают `reads` и читаемый текст условий.
  См. [migration-гайд 0.31](migration-0.31.md).

- **0.30.0** — разделение `Agent`/`Step` завершено: шаги владеют `reads`,
  `Agent` — чистая работа, `Agent` несёт `consumes`; `StepGroup`/
  `create_step_group`/`groups=` удалены, `Pipeline` — authoring-объект и
  определение, а
  `Application(pipeline)` — runnable-приложение; `RunConfig` владеет
  runtime-настройками и ресурсами (включая фабрику `ResourceContext`), а
  `app.daemon()` — путь для планировщика. `Chat` принимает `Pipeline` или
  `Application`; `Runtime` низкоуровневый и импортируется из
  `reactifact.runtime`. См.
  [migration-гайд 0.30](migration-0.30.md).
- **0.25.0** — в основном аддитивная эргономика: `scope=` у `Step`/`@step`,
  `Unscoped()` для истории между ходами, рецепт `TurnContext`, side-effect-only
  шаги, типизированный `CurrentRequest`, `Step.progress`, конфиг
  `[tool.reactifact]`, `skills install --target opencode|all|auto`. Два
  запланированных удаления ломают совместимость: `EmbeddingSource`
  (используйте knowledge-слой + `IndexSource`) и shim-модули инструментов из
  0.20 (используйте `reactifact.tools.*`). См.
  [migration-гайд 0.25](migration-0.25.md).
- **0.24.0** — CLI/daemon/MCP/HTTP-адаптеры, `check`, `new agent`,
  `demo --web`, pipeline tools и HITL/approval-рецепты. LLM-хелперы
  (`structured_llm`, `json_schema_llm`, `llm_reply`, `chat_complete*`,
  `StructuredLLM.call`) теперь принимают `LLMProvider` (или `None`), а не
  `Context`. `Agent`, `create_agent`, `validate_agents`, `agents=` и модуль
  `reactifact.agents` удалены; используйте `StepGroup`, `create_step_group`,
  `validate_contracts(groups=...)` и `groups=`.
- **0.23.0** — типизированный фасад `Chat` (`answer/traces/lifespan/test_client`),
  DI тулов через `Inject`/`Depends`, типизированные результаты и
  структурированные ошибки тулов, function-first `PlanExecute`/`ReflectionLoop`,
  tail-сэмплирование и retention трейсов. `Produce`/`@produce`/`ProduceCall`,
  `also_creates=`/`reacts_to=` и `Effects.ask/resume/act` удалены (у последних
  не было отдельного deprecation-релиза; используйте `Human`/`Outbox`);
  оставшиеся deprecated-мосты описаны в migration guide 0.23.
- **0.22.0** — CLI-scaffolding (`new app|daemon`, `doctor`) и встроенные
  FastAPI/daemon-шаблоны (FastAPI остаётся опциональным extra ядра);
  provenance-aware `MemoryStore` с индексацией после commit; per-request
  ресурсы чата; типизированные run-события, checkpoints/forks, retries/timeouts,
  tool record/replay, swarm/map_reduce, optimistic concurrency/merge policies,
  типизированные HITL-ответы и trace scopes. `Produce`/`ProduceCall`/`@produce`
  уходят из top-level `__all__` и удаляются в 0.23.0.
- **0.21.0** — опциональный code-first слой `reactifact.knowledge`:
  `Connector → RawDocument → Document → Chunk → Index`, инкрементальное
  состояние `DocStore`, `FilesystemConnector`, hybrid BM25 + RRF, индексы
  `MemoryIndex` / `SqliteIndex` / `QdrantIndex` / `ChromaIndex` /
  `PgVectorIndex`, hook `rerank=` и `llm_reranker`, опциональный knowledge
  status router. `IndexSource` / `IngestStep` — явные мосты в `Source` / `Step`;
  новых runtime-зависимостей у ядра нет.
- **0.20.0** — новая core-линия. `Step`/`@step` заменяют авторский слой
  `Produce`; класс-шаги получают `effects: Effects` (`self.effects` удалён);
  `Artifact` — frozen handle поверх content-addressed version store; сессии
  используют v2-формат `blobs`/`data_ref`; старый набор примеров удалён.
  `Produce`, `ProduceCall`, `@produce`, `StepGroup.produces`,
  `Artifact.at/history/diff` и top-level shims инструментов остаются
  импортируемыми на окно совместимости 0.21; `Produce`/`ProduceCall`/`@produce`
  больше не входят в top-level `__all__`; `Produce`/`ProduceCall`/`@produce` удалены в 0.23.0, старые имена `Agent` удалены в 0.24.0, остальные мосты сохранены до 0.24.x.
- **0.14.0** — поведенчески заметные (не ломающие) изменения:
  - `Budget.max_seconds` теперь **жёсткий** дедлайн хода: runtime отменяет
    генерацию в полёте, когда он истекает (зависший LLM-вызов действительно
    прерывается), и завершает ход `RunOutcome.BUDGET_TIME_EXCEEDED`; батч
    триггеров отменённой генерации остаётся в очереди для resume. Раньше
    проверка шла только между генерациями, и прогон мог её перескочить.
  - Появляется `RunOutcome.STOPPED`, когда `Runtime.request_stop()` /
    `ashutdown()` завершает прогон на границе генерации.
  - Логи молчат по умолчанию — под `reactifact.*` ничего не пишется, пока не
    вызван `configure_logging()`.
- **0.7.0** — `Context.merge_from` теперь сохраняет `id` артефакта,
  существующего в `other`, но отсутствующего в `target` (раньше генерировал
  новый). Если вы полагались на старое поведение с генерацией id — вряд ли,
  т.к. оно молча отвязывало слитый артефакт от любой relation, указывающей
  на его исходный id — передайте артефакт через `create(data, id=new_id())`
  сами перед merge, чтобы сохранить старый эффект.
- **0.2.0** — `reactifact/__init__.py` реэкспортирует только core-поверхность
  (~40 имён вместо ~150); eval, tracing, checkpoint/branch-бэкенды, chat/web
  слой, адаптивный scheduler, replay, structured-LLM хелперы, viz и
  prompt-шаблоны переехали в импорты из своих сабмодулей. Ничего не
  переименовано — полный список before/after в записи `### Breaking`
  `CHANGELOG.md`.
- **0.4.0-rc1** — `LLMRequest.temperature` был захардкожен как `0.7`, стал
  `float | None`; `None` теперь означает «не передавать поле → дефолт
  провайдера», а не «использовать `0.7`». Форма вызова та же, поведение
  генерации — другое, ошибки не будет — если код полагался на старый неявный
  дефолт, передайте `temperature=0.7` явно (на вызов или на провайдер).
- **0.1.0-rc1** — `Produce` больше не возвращает `Patch`; вместо этого пишет
  `effects.create/update/link/ask/resume` и возвращает `None` (см.
  [effects](effects.md)). `InterruptPatch`, `Patch.merge_existing_patch` и
  `Patch.to_dict` удалены.

## Критерии релиза {: #release-checklist }

Что должно быть верно перед выпуском — и конкретно планка выхода из pre-1.0 и
релиза **1.0.0**:

- [ ] `uv run python -m pytest -q` зелёный, покрытие не ниже порога
      `fail_under` (а `reactifact/quota.py`, `metrics.py`, `eval/` — не в хвосте).
- [ ] `uv run python -m mypy` и `uv run python -m ruff check` /
      `ruff format --check` чисты.
- [ ] `uv run --group docs mkdocs build --strict` чист (это проверяет CI).
- [ ] Публичная поверхность не менялась иначе, чем фиксируют freeze-тест
      (`tests/test_public_api.py`) и §Стабильность `docs/ru/api.md`; любое
      переименование/удаление имеет запись `### Breaking` и окно депрекейшена.
- [ ] Wheel-smoke проходит в чистой venv (`uv build`, импорт, CLI).
- [ ] `CHANGELOG.md` переносит `[Unreleased]` под `## [X.Y.Z] — <дата>`.
- [ ] `tests/test_version.py` проходит (метаданные дистрибутива
      совпадают с `reactifact.__version__`).

**Критерии 1.0** (всё выше, плюс):

- [ ] Два подряд минорных релиза без записи `### Breaking`.
- [ ] Каждый задокументированный `__all__` подмодуля зафиксирован freeze-тестом
      и отражён в `docs/ru/api.md`.
- [ ] У поверхностей safety/eval/observability (guardrails, authz, quota, eval,
      online eval, metrics, tracing) есть документация и тесты.
- [ ] В контракт не протекают гарантии уровня `rc`/`Unreleased`.

## Цикл релиза

```bash
# 0) версия, которую режете (pyproject.toml и CHANGELOG совпадают)
VERSION=0.35.0

# 1) проверки
.venv/bin/python -m pytest && .venv/bin/python -m mypy \
  && .venv/bin/python -m ruff check && .venv/bin/python -m ruff format --check \
  && .venv/bin/lint-imports && uv lock --check

# 2) версия и чейджлог

# 3) сборка (сначала очистите stale build/ + dist/: setuptools переиспользует build/lib)
rm -rf build dist *.egg-info
uv build                         # dist/reactifact-$VERSION-py3-none-any.whl + sdist

# 4) проверка wheel в чистом venv (не workspace — чтобы не цеплял PYTHONPATH)
uv venv /tmp/reactifact-rc
uv pip install --python /tmp/reactifact-rc/bin/python dist/reactifact-$VERSION-py3-none-any.whl
/tmp/reactifact-rc/bin/python -c "import reactifact; print(reactifact.__version__)"
/tmp/reactifact-rc/bin/reactifact --help          # console-скрипт на месте
unzip -l dist/reactifact-$VERSION-py3-none-any.whl | grep -E "examples/|tests/|tracing/templates"

# 5) тег
git tag v$VERSION && git push origin v$VERSION

# 6) публикация только новых файлов, а не старого dist/ (токен PyPI в env)
uv publish --publish-url https://upload.pypi.org/legacy/ dist/reactifact-$VERSION*
```

Шаблоны в `reactifact/templates` пиннят `reactifact>=` и проверяются smoke-прогоном сгенерированного проекта; при выпуске поднимайте пин вместе с версией.

## Что входит в дистрибутив

Wheel пакует только пакет `reactifact` (setuptools `packages.find` исключает
`examples`/`tests`) плюс шаблоны трейс-дашборда
(`reactifact/tracing/templates/*.html`, `*.css`, `*.svg` и `*.js`). Sdist
дополнительно несёт тесты для
упаковщиков; примеры и docs остаются в репозитории и служат
документацией-примером.

## Откат

Сломанный `rc` чинится в следующем `rc`/релизе — историю тега не переписываем.
Патч-релизы строго обратно совместимы (§61).