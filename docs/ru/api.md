# Справочник API

Символы верхнего уровня, экспортируемые `reactifact` (см. `reactifact/__init__.py`).
Формат по группам: имя — роль в одну строку. Детали — в док-строках модулей —
см. [автосгенерированный референс](../reference/index.md) (только на английском,
докстринги в коде не переведены): сигнатуры, типы и полный текст докстринга
рендерятся прямо из исходников на сайте документации, а не копируются сюда
вручную.

Страницы по областям: [Knowledge](../reference/knowledge.md),
[Evaluation](../reference/eval.md), [Sources](../reference/sources.md),
[Providers](../reference/providers.md), [Recipes](../reference/recipes.md),
[Tracing](../reference/tracing.md).

## Стабильность

reactifact всё ещё pre-1.0 (`0.41.0`), но не `rc` — поверхность ниже это
стабильный контракт, а не движущаяся цель. Он **проверяется машиной**:
`tests/test_public_api.py` фиксирует `reactifact.__all__` и экспорты
канонических подмодулей (`reactifact._group`, `reactifact._step`, `reactifact.consume`,
`reactifact.chat`, `reactifact.tools.use`, `reactifact.eval`,
`reactifact.recipes`, `reactifact.providers`, `reactifact.tracing`) и
документированные публичные слои (`reactifact.knowledge`, `reactifact.quick`,
`reactifact.masking`, `reactifact.audit`, `reactifact.redaction`, `reactifact.viz`,
`reactifact.web`, `reactifact.testing`, `reactifact.a2a`, `reactifact.mcp`,
`reactifact.replay`, `reactifact.verify`, `reactifact.metrics`,
`reactifact.guardrails`, `reactifact.authz`, `reactifact.quota` и другие),
поэтому новый экспорт там добавляется осознанно (и документируется), а не
случайно.

- **Публичный API = каждое имя в `reactifact.__all__`** и в запиненных
  подмодулях выше, включая опциональные поверхности knowledge, quick, masking,
  audit, redaction, viz, web, testing, MCP и A2A. Если
  что-то импортируется из `reactifact`, но не входит в `__all__` — это
  внутренняя деталь без гарантий совместимости. Например,
  `reactifact.relations.RelationGraph` и `reactifact.commit_log.CommitLog`
  существуют потому, что `Context` разбили на модули поменьше ради
  читаемости, но ни один из них не экспортируется: поддерживаемая
  поверхность — это `Context`, а не они.
- **SemVer в pre-1.0-стиле**: минорный бамп (`0.24.0` → `0.25.0`) может добавить
  символы или, в редких случаях, изменить поведение так, что `CHANGELOG.md`
  явно пометит это `Breaking` — минорные релизы до 1.0 всё ещё позволяют
  reactifact исправить архитектурную ошибку. Патч (`0.14.0` → `0.14.1`) никогда
  не убирает и не переименовывает публичный символ и никогда не меняет
  задокументированное поведение — только чинит баги относительно него.
- **Депрекейшен**: символ на пути к удалению остаётся импортируемым и работает
  минимум один минорный релиз; он помечается deprecated в docstring и в
  `CHANGELOG.md` (с заменой) до любого удаления, а удаление происходит только в
  минорном релизе под заголовком `### Breaking`. Если удаление не может ждать,
  это явно указывается в `### Breaking` и в migration-гайде (такое исключение —
  `Effects.ask/resume/act` в 0.23).
- **Любое ломающее изменение помечено в `CHANGELOG.md` заголовком
  `### Breaking`**, даже в pre-1.0 релизе — см. [release.md](release.md). Если
  перед апгрейдом читать только один раздел — читайте этот.
- **1.0 означает, что эта страница замирает**: [критерии релиза](release.md#release-checklist) —
  это планка выхода из pre-1.0; после него действует SemVer 1.x (никаких
  ломающих изменений в миноре).
- Всё, что находится под `reactifact.cli.*` за пределами задокументированных
  подкоманд `python -m reactifact …`, а также любые тест-хелперы модулей —
  деталь реализации, даже если формально импортируется.

## Карта импортов

Top-level `reactifact` — удобный shortlist для core-примитивов и главных
фасадов. Специализированные объекты живут в каноническом подмодуле; оттуда
импортируйте, когда нужна полная поверхность:

| Что | Канонический импорт |
| --- | --- |
| шаги, агенты, return-style инструкции, аннотации входов | `from reactifact._step import Select, SelectSpec, Step, step`; `from reactifact._group import Group, HITLToolGroup, ToolUseGroup`; `from reactifact.selector import Condition` |
| advanced consume/runtime-specs (authoring — `Select`/`on=`) | `from reactifact.consume import Consume, IdempotentConsume, JoinConsume`; `Consume[T](T, condition=lambda artifact: ...)` типизирует предикат как `Artifact[T]`, а `Pipeline.branch(key=...)` типизируется из `on: type[T]` |
| chat-хуки и память | `from reactifact.chat import Chat, ChatReply, ChatMemory` |
| tool loops | `from reactifact.tools.use import ToolUse, NativeToolUse, ToolUseHITL` |
| агент/subflow как инструмент | `from reactifact.tools.agent import AgentAsTool` |
| провайдеры и их спецификации | `from reactifact.providers import EmbeddingSpec, LLMProvider, LLMSpec` |
| рецепты | `from reactifact.recipes import ScopedCleanup, TurnContextStep` |
| верификация | `from reactifact.verify import Verify` |

`reactifact._step` и `reactifact._group` — канонические пакеты. `Step`, `Select`,
`SelectSpec` и `step` импортируются из `reactifact._step` (или из верхнего
`reactifact`), а `Group`, `ToolUseGroup`, `HITLToolGroup` — из `reactifact._group`.
`Group` — единственная группа: шаги, policy и `consumes` живут в одном
объекте. `Group` также импортируется с top-level (`from reactifact import Group`).
`Consume` — advanced runtime-spec (то, что строит `Select.to_consume()`);
wake-контракты пишутся через `Select` и `on=`.
`Pipeline.on` — канонический вызов проводки, а `Runtime(groups=...)` —
канонический параметр runtime. `Consume` и lifecycle-consume классы —
advanced runtime-spec’и: импортируйте их из `reactifact.consume`.

`reactifact.__all__` остаётся shortlist’ом для `Context`, `Artifact`, `Step`, `StepInvocation`,
`Group`, `StepReaction`, `Select`, `Effects`, `Pipeline`, `Application`,
`RunConfig`, `Chat`, `Budget`, `ResourceContext`, `ResourcesFactory`, `ResourcesSpec`,
lifecycle-consume’ов, `CurrentRequest`, аннотаций входов и инструментов.
Freeze-тест фиксирует и top-level набор, и `__all__` канонических подмодулей.

## Legacy-фасад совместимости (`reactifact.quick`)

`reactifact.quick` остаётся импортируемым ради совместимости, но это **не
рекомендуемый путь для нового кода**: используйте `recipes.llm_step` и явную
проводку `Pipeline`/`Application` (см. [Быстрый старт §0](quickstart.md) и
[Рецепты](recipes.md)). У каждого объекта по-прежнему есть `.agent`/`.agents` и
`.context` запуска, поэтому старые вызовы продолжают работать во время миграции.

| Символ | Роль |
| --- | --- |
| `agent(system, schema)` | один структурированный вызов LLM → один типизированный артефакт |
| `rag(sources)` | поиск → материализация → ответ, с провенансом `supported_by` |
| `tools_agent(system, tools, human=False)` | LLM + тулы (`human=True` → HITL-вопросы) |
| `chat_agent(pipeline)` | настроенный `Chat` над `Pipeline`/`Application` (по умолчанию store в памяти) |
| `Question` / `Doc` / `Answer` | обобщённые модели артефактов, которые использует фасад |

## Context и состояние

| Символ | Роль |
| --- | --- |
| `Context` | версионируемое рабочее состояние; ресурсы; `request` (per-request mapping активного хода); запросы; `latest(Model)`; announce; diff/checkout (`at(version)` для снапшота); `compact(keep_commits=, keep_versions=)` для ограничения истории (`compacted_at`); `apply_commit(commit)` проигрывает коммит в живое состояние (путь загрузки append-only сессии) |
| `View` | результат типа-запроса (`context.view(...)`) |
| `RuntimeResources` | провайдеры + источники + ресурсы приложения; `RuntimeResources.from_env()` собирает llm/embedder/image из стандартных env-переменных для демо (отсутствующие остаются `None`, `llm=`/`embedder=`/`images=` переопределяют); `register(Type, instance, owned=False)` / `get(Type)` / `require(Type)` / `has(Type)` / `registered_types` для типизированных коллабораторов (`ResourceKey[T]`, когда их два одного типа); инжектируйте `resources: RuntimeResources` в шаг/тул, если нужно несколько keyed-значений в одном теле; явная регистрация выигрывает у артефакта того же типа; `owned=True` передаёт ресурс в `aclose()`; строковые `get`/`set` остаются escape hatch'ом (`additional`); `redactor=` вычищает текст трейсов; текст в трейсе ограничивается через `Tracer(limits=TraceLimits(max_data_chars=…))`; `await resources.aclose()` закрывает owned-ресурсы (LIFO), затем HTTP-клиенты llm/embedder (duck-typed, async `aclose()` или sync `close()`) — вызывайте сами при завершении; `record_tool_args=True` пишет аргументы тулов в `ToolRun` (вычищаются `redactor=`) |
| `ResourceContext` | `session_id`, типизированный `request` и опциональный `tick`, которые получает фабрика `resources` |
| `ResourcesFactory` / `ResourcesSpec` | публичные типы для `RunConfig.resources`: `RuntimeResources`, фабрика `ResourceContext -> RuntimeResources` или zero-arg фабрика; `ResourcesSpec` — полный union, который принимает `RunConfig` |
| `ResourceKey[T]` | типизированный ключ для регистрации двух ресурсов одного типа (primary/replica, per-tenant). В шаге/туле запрашивайте его через `Annotated[T, KEY]`; `T` может быть `list[...]`, callable, протоколом или скаляром. |
| `ResourceScope` / `RuntimeResources.scope(factory)` | `async with`-билдер: создаёт ресурсы на текущем loop и закрывает на выходе — loop-safe способ владеть провайдерами |
| `current_request()` | request-маппинг активного хода (то же, что `StepInvocation.request`) |
| `CurrentRequest` | read-only `Mapping` из `Runtime.arun(request=...)`; инжектируйте `request: CurrentRequest` (или используйте `Step.request`/`inv.request`) вместо contextvar |
| `Commit`, `Read`, `Write` | учёт версий и записанные операции провенанса |
| `ContextCheckpoint` | лёгкое представление одного коммита (`id`, `version`, `parent_ids`, `created_at`, `author`, `message`, `writes`); `context.checkpoints()`, `context.checkpoint(id/version)`, `context.at(checkpoint)` |

## Артефакты и изменения

| Символ | Роль |
| --- | --- |
| `Artifact` | неизменяемый handle `(id, version, data, content_hash)`; история — в `Context` (`artifact_version`/`version_history`/`find_versions`) |
| `ArtifactKey` | стабильная типизированная схема id: `ArtifactKey(Answer, prefix="answer", field="query_id")` → `answer:<id>`; bound-строка для `Ensure`/`Emit`/`Context.create`, unbound-ключ для `Select.idempotent(AnswerKey)`; явный prefix переживает переименование модели |
| `Guard` | условие запуска шага: `@step(guard=Guard.idempotent(AnswerKey))`, `Guard.field(...)`, `Guard.ready(...)`, `Guard.has(...)`, `Guard.all/any/not_`, `Guard.custom(...)`; `pre` — до разрешения входов, `post` — на собранных входах; отказ пропускает шаг без `MissingInputError` |
| `ArtifactConflict` | конфликт optimistic-concurrency: `effects.update(..., expected_version=…)` / `Context.update` ожидал другую версию; runtime проверяет всю generation до применения хоть одного patch |
| `reactifact.hashing` (`canonical_json`, `content_hash`, `sha256_hex`, `domain_hash`, `verify_domain_hash`, `HASH_PREFIX`) | общий canonical JSON и версионированное/доменное хэширование; `ArtifactVersion.content_hash` и id коммитов делегируют сюда; `NaN`/`Infinity` отклоняются |
| `register_type(Model, *, type_id=, aliases=, migrate=)` (`reactifact.types`) | стабильная персистентная идентичность типа: переименование/перенос модели больше не ломает загрузку старых сессий/коммитов/событий. `type_id_of`/`resolve`/`migrate_payload`; дефолтный id — qualified name |
| `Patch` | скомпилированный набор изменений рантайма (транспорт); шаги пишут эффекты (`effects`/`inv.effects`), `Patch` собирает рантайм |
| `reactifact.operations` (`Create`/`Update`/`Delete`/`Link`/`Unlink`/`Relation`) | скомпилированные операции, которые несёт патч (§12) |
| `Create`, `Update`, `Delete`, `Link`, `Unlink`, `Relation` | записи операций, из которых строятся патчи |
| `Context.apply_patch(patch, author=, message=)` | применяет `Patch` атомарно одним коммитом вне хода runtime (валидация версий, writes, commit log/events); пустой патч отклоняется |
| `Context.erase` / `Tombstone` | удаляет payload артефакта из состояния, всех версий, связей и истории (коммиты чистятся до content-free delete, сериализованные blobs его больше не содержат) и оставляет `Tombstone`-артефакт без содержимого; в отличие от `delete`, история вычищается |

## Агенты и шаги

| Символ | Роль |
| --- | --- |
| `Group` | единица планирования: `Group(steps=[...], on=..., name=..., retry=..., timeout=..., fallback=..., fallback_on=..., fallback_skip=..., priority=..., concurrency_limit=..., capabilities=..., wakes=...)`. `wakes=` — advanced/internal wake-предикат, а не authoring-контракт. Владеет контрактом пробуждения и политикой, общей для его шагов; `Pipeline.on(...)` создаёт группу; `Pipeline.mount(group)` подключает готовую группу, у которой уже есть wake-контракт; `on=` принимает тип артефакта, фильтр `Select[T]` или `Consume`; `group.on` отдаёт wake-контракт, а `group.wake_source` показывает `explicit`/`reaction`/`steps`/`none`. `Group.as_units()` отдаёт expansion-форму, а `group.produces` — вычисляемое объединение выходов шагов (в порядке объявления, без дублей). `Pipeline.groups` отдаёт эти единицы. Pipeline-фрагмент предоставляет `pipeline_groups(name=, consumes=)`. `steps=` принимает и `StepReaction(step, on=...)`, а `group.step(step, on=...)` добавляет один шаг; реакция заменяет неявный gate этого шага по типизированным входам. Шаг без реакции сохраняет reactive-дефолт: его обязательные типизированные входы сужают событие и держат шаг, пока входы не появятся. Если реакции есть у всех шагов и `on=` не задан, wake группы — объединение реакций |
| `StepReaction(step, on=...)` | один `Step` плюс его собственный wake-контракт внутри `Group`: группа просыпается на объединение, а шаг выполняется только когда событие подходит под его `on=` (тип артефакта, `Select[T]` или `Consume`). Заменяет неявный gate шага по типизированным входам, поэтому его типизированные параметры становятся чистыми reads (отсутствующий обязательный read — `MissingInputError`, а не тихий skip). Сам `Step` остаётся чистым и его можно переиспользовать в другой группе с другой реакцией. Если каждый шаг описан через `StepReaction`, а `Group.on=` не указан, wake-контракт группы — объединение реакций; при явном `Group.on=` каждый тип реакции должен быть в нём (`validate()` иначе сообщает о мёртвом шаге). |
| `PipelineFragment` | протокол переиспользуемой группы agent'ов: один `pipeline_groups(name=, consumes=) -> Sequence[Group]`; `Pipeline.on(trigger, fragment)` вызывает его. Tool-loop и составные рецепты — фрагменты (tool-фаза + finish-фаза) |
| `Condition` / `SelectSpec` | `Condition` — небольшое дерево предикатов для `Select.by_field`/`by_status` (`equals`, `in_`, `exists`, `all_of`, `any_of`, `not_`); `Select.describe()` возвращает `SelectSpec` с `mode`, `events`, `unscoped`, `idempotent`, `after_delete`, `condition` и `condition_data` для контрактов/UI. Обычные callable и `where()` продолжают работать |
| `Select` | метаданные выбора входа для `Annotated[T, Select...]`: `Annotated[Doc, Select.by_field("kind", "policy")]`, `Annotated[list[Doc], Select.all()]`, `Annotated[Event, Select.after_delete(Scratch)]`, `Annotated[Answer, Select.idempotent(AnswerKey)]`, `Select.all().unscoped()` (между ходами). Обычная аннотация — дефолт (latest для одного значения, all для `list[T]`); опциональность — из `T | None`. `consumes` agent'а решает, когда группа просыпается; `Select` решает только, какие артефакты видит параметр. `Select.by_fields({"kind": "policy", "status": ("!=", "draft")})` строит all-of условие из mapping полей (простое значение = равенство; tuple-операторы `!=`, `in`, `not_in`, `exists`). `Select.by_id(id)` и `Select.by_key(ArtifactKey, *values)` матчат ровно один id артефакта (для key-формы — `AnswerKey(qid)`); в контракте это `id == ...`. Ключ определяйте на уровне модуля, если шаг использует `from __future__ import annotations`. `Select.when(callable)` и `Select[T].when(callable)` — constructor-формы и получают артефакт, как `Condition` и `Consume.condition`; условия комбинируются через `Select.by_fields`/`Select.where`, а не вызовом `.when` на существующем selection. `select.describe()` возвращает структурный `SelectSpec`. `Select.mode` по умолчанию `auto`; `all()` требует `list[...]`, `latest()` — скаляр. `Select[T]` связывает тип для standalone-фильтра `pipeline.on(...)` (`Select[Doc]` или `Select[Doc].by_field("kind", "policy")`); кортеж объединяет фильтры разных типов через OR, а `Join(...)` — через AND по ключу корреляции. Typing-friendly `Annotated[T, Latest()]` — контекстный read (не собирается и не гейтит); legacy `Latest[T]` удалён. `Select` на параметре только выбирает, какой артефакт читать; реакцией владеет `pipeline.on(...)`. Для wake-контракта `Select[T].debounce()` схлопывает события одного поколения, `.read_only()` оставляет тип входом без пробуждения, `.absent(U, key=...)` требует отсутствия U, `.subclasses()` включает наследников. История — `Select.all().unscoped()`. `Consume` остаётся advanced/internal runtime-spec и compatibility-импортом; новый код пишется через `Select`. `Select[T]` — каноническая запись; `Select(Type)` не поддерживается — тип указывается только в `Select[T]`. |
| `Runtime(groups=..., pipeline=..., turn_schedule=...)` | низкоуровневый движок одного хода на существующем `Context`; `pipeline=` выводит группы и стратегию хода из определения (несовместим с `groups=`); `groups=` принимает явные `Group`; `turn_schedule=` переопределяет стратегию. `Application`/`Chat` создают его сами (`app.runtime(context)`, `app.chat()`), обычному коду импортировать не нужно |
| `Application.runtime(context, **kw)` / `.run_context(context)` / `.arun_context(context)` / `.astream_context(context)` | привязывают конфиг приложения к существующему `Context` (сессия, стриминг, несколько засеянных артефактов). Источники/типизированные ресурсы контекста остаются главными; отсутствующий `llm` заполняется из `config=`, а `override()`-подмены применяются. `runtime()` принимает ключи `Runtime`, например `session=`, `dispatcher=`, `scheduler=`; слитые ресурсы остаются привязанными к контексту (`clear_overrides()` их не отменяет) |
| `Chat(pipeline, *, config=RunConfig(...), store=...)` | типизированный чат-фасад над `Pipeline`/`Application` (pipeline владеет agents и seed/answer-типами). Канонический вызов — `app = pipeline.to_application(); chat = app.chat(...)`: он использует validation/tracer/trace store приложения и применяет `app.override()`; `config=` заменяет конфиг приложения целиком; `trace_store=` заимствует существующий store. API: `invoke/stream/history/answer`, `seed_factory`, `per_turn`, `resume_pending=`, `router()`, `http()`, `test_client()`, `store=`. Сырой `Pipeline` валидируется по умолчанию (`validate=False` отключает); `resource_types=` добавляет типы ресурсов в seeds; `config.resources` задаёт app-wide инстанс или фабрику `ResourceContext`, и фабрика владеет каждым возвращённым инстансом. Pending `PendingQuestion` делает дефолтный ответ `waiting: true` со структурным `question`; `resume_pending=True` превращает следующий ход в ответ на него. `.validate()` / `.describe()` повторяют Pipeline и принимают `with_memory=`; `.http()` — FastAPI-приложение с сессиями; `.session(id)` отдаёт read-only `SessionView` для тестов/диагностики; `.close()`/`.aclose()` и `async with` закрывают trace store и ресурсы, которыми владеет Chat. Chat из `app.chat()` наследует lifecycle приложения — входите через `async with app` или FastAPI lifespan, не `async with chat`. |
| `Pipeline(name=..., seed_type=..., seed_field="text", answer_type=..., extra_seed_types=, extra_terminal_types=, allow_cycles=)` | объект авторской проводки и переиспользуемое определение. `init` принимает только статический контракт: primary `seed_type`/`answer_type` (Chat/HTTP/tool), дополнительные seed/terminal-типы для валидации и объявление ожидаемых циклов; `.seed_types`/`.terminal_types` отдают объединённые наборы. Проводка — `pipeline.on(trigger, step)` для одного шага, `pipeline.on(trigger, Group(steps=[...]))` для нескольких, `pipeline.mount(group|subpipeline|sequence)` для уже собранных групп, `branch(on=, key=, cases=, default=...)` (каждый case — `Group`, сырой `Step` или их последовательность; ключи case — строки или члены `Enum`; label берётся из значения), `stage(name, reopen=, wake=)`. `groups` — проводка (шаги + consumes/triggers + политика); `.branches` — объявленные `Pipeline.branch` группы. `.validate(allow_cycles=...)`/`.describe()`/`.wiring()`/`.mermaid()` статические; `.describe()` включает branches, `.mermaid()` группирует их. `.wiring(validate=True)` — читаемое представление (step/wake/gate/reads/produces/deletes/scope плюс инвентарь артефактов); он помечает `!!`/`~` проблемы валидации, а `validate=False` их пропускает; после `to_application()` валидированный отчёт кэшируется. `wiring().why(step)` раскрывает один шаг, `wiring().artifact(name)` отдаёт producers/consumers/required_by артефакта, `wiring().filter(group=, artifact=)` сужает, `wiring().diff(previous)` показывает изменения топологии, `wiring().overlay(trace)` накладывает прогон, `wiring().to_mermaid()` — artifact-first поток (`artifact_mermaid()` — shortcut). `.artifacts()` возвращает только инвентарь. Стратегия хода следует из определения: staged при наличии стадий, иначе reactive |
| `PipelineDefinition` | общий base для `Pipeline` (`groups`, `seed_type`, `answer_type`, `validate`/`describe`/`mermaid`, `turn_schedule`) |
| `Branch` | одна условная routing-группа из `Pipeline.branch`: `on`, `key`, `cases`, `default` и `outputs` (возможные типы артефактов по case). Case принимает `str` или один тип `Enum`; `key` может вернуть член или его `.value`, а label в контрактах/UI берётся из `.value`. Branch — интроспекция, а не доказательство exclusivity |
| `Pipeline.to_application(config=None, *, validate=True, strict=False, resource_types=)` | каноническая граница authoring → runtime: возвращает runnable `Application` для этого определения; `Application(pipeline, ...)` остаётся низкоуровневой формой;
| `Application(pipeline, config=None, *, validate=True, strict=False, resource_types=)` | runnable-приложение: создание валидирует статический контракт и замораживает определение; `resource_types=` передаёт зарегистрированные pydantic-сервисы в валидацию (инстанс `RuntimeResources` сам отдаёт `registered_types`); `.pipeline` — это определение, `.branches`/`.seed_types`/`.terminal_types` повторяют его, `.validation` — отчёт валидации (или `None`, если проверка отключена); `.run`/`.arun`/`.astream` (каждый принимает `invocation=Invocation`), `.run_context`/`.arun_context`/`.astream_context`, `.answer`/`.aanswer`, `.chat`, `.daemon`, `.router`/`.http`/`.as_tool`, `.test_client`, `.override`/`.clear_overrides`/`.overrides`, `.close`/`.aclose`, `async with`, `.validate`, `.describe`, `.mermaid`; владеет ресурсами, бюджетом, tracing, concurrency и `last_result`/`last_context` последнего прогона. |
| `RunConfig` | настройки исполнения для `Application`: `resources` (`ResourcesSpec`: `RuntimeResources`, фабрика `ResourceContext` или zero-arg фабрика), `budget`, `workspace_id` (стабильный trace scope приложения; пустой сохраняет прежнее unscoped-поведение/`request["workspace_id"]`), `tracer`, `max_concurrency`, `isolate_errors`, `on_agent_error`, `lifespan`, `traces`, `trace_sample`; используйте `pipeline.to_application(config=RunConfig(...))` |
| `Daemon(pipeline, *, config=RunConfig(...), seed_source=, interval=, run_once=, max_ticks=)` | низкоуровневый цикл; канонический путь — `app.daemon(seed_source=..., interval=...)`. Принимает Pipeline или `Application`: `seed_source(tick)` может быть sync/async и вернуть `None`, чтобы пропустить тик; graceful SIGINT/SIGTERM, изоляция ошибок тика. `Daemon(tick=fn)` — форма для готовой tick-функции (шаблон daemon) |
| `RunResult` | `.context`, `.runs`, `.outcome`, `.latest(Type)`, `.sources(artifact)`, `.hash`, `.trace_id`, `.trace()` |
| `RetryPolicy` | политика повторов на агента: `max_attempts`, `backoff`, `max_backoff`, `retry_on`; повтор получает свежий `Effects`, поэтому коммитится только успешный patch |
| `run_subflow(parent, *, agents, input, output_type=, isolate=True, link=, source=, inherit_trace=True, inherit_budget=True, …)` | запускает дочерних агентов на изолированном Context (или ветке родителя), опционально линкует выходы к seed, прокидывает tracer и пишет `trace_metadata.parent_run_id`; возвращает `SubflowResult` |
| `SubflowResult` | `context`, `seed`, `outputs`, `output`, `run_id`, `parent_run_id`, `stats` |
| `describe_contracts(agents, branches=...)` / `ContractReport` | статический контракт `on`/consumes/produces/tools плюс branch-группы и производный `wiring` (`WiringReport`); Markdown/JSON/HTML включают таблицы wiring, инвентарь артефактов и `!!`/`~` issues; `Pipeline.describe()` прикрепляет валидированный wiring, `Chat.describe()` — inferred; `ContractReport.to_mermaid()` группирует case'ы в subgraph; CLI `reactifact contracts <module|module:factory> [--format md\|json\|table] [--snapshot PATH] [--diff PATH --fail-on-drift]`; `WiringReport.schema()` — опубликованная Draft 2020-12 JSON Schema, `to_json()` сериализует `to_dict()`, а `contracts --schema` печатает её без пайплайна |
| `validate_contracts(*, groups=, steps=, seeds=, terminal=, budget=, allow_cycles=)` / `ValidationReport` | статическая проверка контрактов по шагам и/или группам (сначала шаги, как в `Runtime`): unknown inputs (errors), dead outputs/never-scheduled/unreachable/cycle (warnings) и `self_wake`, если explicit-группа будит сама себя через ungated step; ограниченный `budget=` или `allow_cycles=True`/`allow_cycles=[типы]` подавляет ожидаемые cycle-warnings; optional/collection-чтения — это `read_guard`, они не создают циклы; `raise_for_errors()`; также предупреждает `step_unreachable`, если gated-входы шага не могут разбудить его agent; CLI `reactifact validate <module|module:factory> [--strict\|--max-warnings N] [--format json]` (или `graph --check`) |
| `Scope` / `Unscoped` / `Consume` / `IdempotentConsume` | декларативная (или декоратор) завязка реакции; `Consume.by_field` для скоуп-событий; `Consume.by_base` / `include_subclasses=True` будит на наследниках marker-базы; `IdempotentConsume(T, id_of=...)` будит, только пока производного id нет; `debounce=True` схлопывает несколько событий одного поколения в один запуск; `Annotated[T, Select.all().unscoped()]` читает T по всем ходам, а не только в `scope` шага; `Scope("query_id", aliases=("turn_id",))` принимает переименованное поле корреляции (первичное поле в приоритете, fallback на alias предупреждает) |
| `Consume.on_create` / `Consume.on_update` / `Consume.on_delete` / `Consume.on_stale` | lifecycle-подклассы `Consume`: будить только на create/update/delete/stale; `Consume.on_delete` требует `event`/`Trigger`, потому что данных уже нет |
| `reactifact.consume.CorrelatedConsume` | срабатывает (и питает входы) только для ключа корреляции, где присутствуют все типы из `require` и отсутствуют все из `forbid` — механизм за `JoinConsume`/`AbsentConsume` |
| `reactifact.consume.Select.join(*parts, key=…)` | фабрика над `CorrelatedConsume`: срабатывает, когда для одного ключа существуют все перечисленные типы |
| `reactifact.Join(...)` | типизированная фабрика `CorrelatedConsume` для `pipeline.on(...)`: `Join(Select[Doc].by_field(...), Select[Turn].by_field(...), key=...)` ждёт, пока для одного ключа появятся все части; типизированные параметры этих типов резолвятся из той же группы, поэтому tuple остаётся OR, а `Join` — это AND |
| `reactifact.consume.AbsentConsume(type, absent_type=…, key=…)` | фабрика над `CorrelatedConsume`: срабатывает для `type`, только если для того же ключа ещё нет `absent_type` |
| `Step` / `@step` | единица работы (также `scope=` / `Step(..., scope=...)`, `produces=()` + `deletes=(T,)` для side-effect-only шагов): класс `run(...)` получает типизированные входы + `effects: Effects`; функция `@step` получает типизированные входы либо один низкоуровневый `inv: StepInvocation`, когда нужны эффект-слот, trigger или request (имя параметра любое; legacy-форма — только неаннотированный `call`/`step_call`). `pipeline.on(trigger, step)` — контракт пробуждения группы; шаг без реакции сохраняет reactive-дефолт, где его обязательные типизированные входы образуют локальный event/readiness-гейт. Используйте `StepReaction`, когда шагу внутри многошаговой группы нужен собственный триггер (тогда типизированные параметры — чистые reads). Tuple — это OR, `Join(...)` — AND разных типов; параметры из join берутся из группы триггера. **Типизированные параметры — это входы**; `Annotated[T, Select...]` сужает выбор (`Select.by_field`, `where`, lifecycle, `idempotent`, `unscoped`). `@step(selects={name: Select})` / `Step(selects={...})` сужает параметры по имени без `Annotated` (проверяется при создании: неизвестное имя, collaborator/resource, union нескольких типов, `Latest()`-read и несовпадение типа — ошибки; inline `Select` на том же параметре конфликтует). Параметры, не названные в `selects`, сохраняют обычный вывод и остаются read-only входами; чтобы они гейтили шаг, назовите их (хотя бы `Select[T]`). Return-аннотация — это дефолтный `produces`: `Answer`, `Answer | None`, `tuple[Answer, Extra]`, `Emit[Answer]`, `Ensure[Answer]`; `Edit`/`Drop`/`Relate` выводят отсутствие create-типов. Сам `produces` — create-контракт из типов моделей: `Answer | None` там отклоняется (шаг может вернуть `None`, не меняя `produces`); `produces=()` — для шага, который ничего не создаёт. Передавайте `produces=` только для effects/dynamic (`-> None`, `-> Patch`, голый `Emit`/`Ensure`). `guard=` добавляет pre/post-условие запуска (`Guard.idempotent`/`field`/`ready`); обычный сервисный параметр обязателен (`MissingResourceError`, если не зарегистрирован); `T | None` даёт честный `None`. Дополнительные create — в том же tuple (`produces=(Primary, Extra)`). `Step[Foo]` удалён; используйте `Step` с `produces`/return-аннотацией (`Step(Foo)` остаётся). `timeout=` — жёсткий дедлайн шага; `retry=`, `priority=`, `concurrency_limit=` и `name=` копируются в неявную группу. Возвращайте `Emit(model, id=..., links=(...))`, когда id/провенанс должны быть явными, `Ensure(...)` — для идемпотентного create, `Edit`/`Drop`/`Relate` — для одиночной мутации |
| `QuestionKind` (`reactifact.interrupt`) | framework-значения `PendingQuestion.kind` (`general`, `approval`, `approve`, `clarify`); доменные `kind` остаются обычными строками |
| `Ask` / `Act` / `Resume` (`reactifact.interaction`) | return-style инструкции взаимодействия: `Ask` создаёт `PendingQuestion`, `Act` создаёт `PendingAction`, `Resume` записывает ответ в существующий `PendingQuestion`. Возвращайте их из шага; вызывайте `.apply()`, если нужен `Handle` до коммита. Они не инжектируются и не экспортируются на top-level |
| `Progress` | инжектируемый эфемерный progress-канал: `progress(message, kind="status", **data)` сразу публикует `ProgressEvent` (тонкая обёртка над `Context.announce`, никогда не коммитится). Шагу, который только объявляет статус и вызывает LLM/инструменты, `Context` не нужен; class-step может использовать `self.progress(...)` |
| `Emit` / `Ensure` / `Edit` / `Drop` / `Relate` | return-style инструкции изменений: create с явным id/links, идемпотентный create (по id или источнику), update полей, delete, link — компилируются в тот же атомарный патч. `Emit` с существующим id обновляет артефакт (`upsert`); `Ensure` пропускает, если он уже есть |
| `Trigger` | вторичное (не артефактное) условие входа шага; `context_condition(artifact, context)` — для условий, которым нужны другие артефакты (join/корреляция); флаг `debounce`, который читает `Runtime` |
| `ToolUseGroup` | блокирующий цикл LLM+инструменты (`system`, `tools`, `max_steps`, `deferred_tool_groups`, `mode`, `max_observation_chars`, `query_id_of`, `goal_of`, `tool_output_redactor`, `native_answer_ok`, `answer_id`/`answer_id_of`, `on_event`); `tool_step=` принимает готовый `ToolUse`/`ToolUseHITL`, `tool_name=` задаёт имя tool-шага (и фильтр `ToolAnswer.agent`), `name=` — display-label, `follow_steps=[...]` задаёт finish-фазу (отдельный `:finish`-агент, consume-ящий `ToolAnswer`), а `tool_on=`/`finish_on=` явно добавляют wake-контракты двум фазам. `steps=` больше не принимается |
| `HITLToolGroup` | цикл LLM+инструменты с паузами на ответ человека (`max_asks`, отчёт о возобновлении); явный `steps=` мержится с внутренним tool-шагом |
| `ToolUse`, `NativeToolUse`, `ToolUseHITL` | шаг цикла инструментов: `mode="json" | "native" | "auto"`; native использует `run_tool_loop`/provider tool calls + textual fallback, auto откатывается на JSON. `ToolUse` объявляет `ToolAnswer`; `ToolUseHITL` объявляет `ToolAnswer`/`Observation`/`PendingQuestion` и ждёт ответа человека. Хуки: `query_id_of(artifact)` (дефолт `artifact.id`), `goal_of(context, trigger, query_id)`, `tool_output_redactor(context, tool_id, args, text)`, blocking-хук `native_answer_ok(text)`, `answer_id`/`answer_id_of` для stable id `ToolAnswer` (запись через `create_once`) и `on_event(name, payload)` у `ToolUse`/`NativeToolUse` для событий цикла. `@tool(progress="...")` форматирует статус вызова в JSON и native циклах. Подкласс может использовать `self.progress(...)` и возвращать `Emit`/`Ensure` (базовый возвращает `Any`) |
| `DeferredToolGroup` (`reactifact.tools.use`) | группа инструментов, чьи схемы не попадают в промпт, пока встроенный инструмент `load_tools` в `ToolUse` их не запросит (только `ToolUseGroup`/`ToolUse`, не HITL-вариант) |
| `Injected` | сокращение для `Annotated[T, Inject()]` — инжектируемый параметр тула/шага (когда обычный класс неоднозначен); `Inject` — базовый маркер, `Depends` — FastAPI-совместимый алиас. Обычный class-параметр инжектится без маркера; `Service | None` — optional collaborator и не попадает в схему инструмента. **Pydantic-модель — это аргумент**, если не помечена `Injected[...]` или keyed-аннотацией `Annotated[T, KEY]`: `settings: Settings` уходит модели, `settings: Injected[Settings]` резолвится из `RuntimeResources` |
| `Tool`, `FunctionTool`, `tool`, `ToolOutput`, `ToolError` | абстракция и регистрация инструментов; `@tool(progress="Смотрю {service}")` задаёт локализованный шаблон статуса для tool loop; `Tool.execute` инструментируется один раз (trace `ToolRun` + hooks + record/replay) и для прямых вызовов, и для `execute_tool`; `@tool(retry=RetryPolicy(...), timeout=...)` ретраит вызов; параметр с обычным классом инжектится из `RuntimeResources` (и не попадает в схему); pydantic-результат заполняет `ToolOutput.data`; `ToolOutput.failed(ToolError(code=, message=, retryable=))` даёт типизированную ошибку, а `ToolOutput.error` остаётся обычной строкой |
| `ToolAnswer`, `Observation` | результаты инструментов и наблюдения модели (протокол цикла) |
| `PendingQuestion` | HITL-примитив: приостановленный вопрос, ждущий ответа человека, возобновляется через `Resume(...)`; опциональные `resolution_schema`, типизированный `resolution_data`, хелперы `approved()` / `answer_text()` |
| `Effects.update(artifact, *, expected_version=…, **fields)` | обновление полей существующего артефакта; `expected_version=` включает optimistic concurrency (`ArtifactConflict` вместо last-write-wins) |
| `PendingAction` | записанный внешний side effect (`kind`, `idempotency_key`, `payload`, `status`, `attempts`); выполняется один раз через `Runtime(dispatcher=...)`, затем `dispatched` / `failed` (`retry_action` возвращает в очередь) |

`Group` — каноническая группа (шаги + `consumes` + policy); `Step` живёт
в `reactifact._step`.

## Runtime

| Символ | Роль |
| --- | --- |
| `Runtime` | будит агентов по событиям; `run` / `arun` / `astream` (каждый принимает `request=Mapping` и `invocation=Invocation`); `turn_schedule=` выбирает стратегию хода (`ReactiveSchedule`/`StagedSchedule`); `pipeline=` выводит агентов и стратегию из определения; `scheduler=` остаётся адаптивной политикой порядка работ; `astream_events(stream_mode=...)` отдаёт типизированные `RunEvent`; бюджет и параллельность; `isolate_errors=True` + `on_agent_error(agent, event, exc)`, чтобы исключение одного агента не обрывало весь запуск (по умолчанию — пробрасывается, §69); `dispatcher=async (context, action)` дренирует outbox `PendingAction` после каждого коммита (один раз на стабильный id, удерживая ход живым, пока outbox не пуст); `on_dispatch_error(action, exc)` срабатывает, когда диспетчер падает (действие помечается `failed`, исключение пробрасывается); `flush_pending_actions()` дренирует без поколения (например, после `merge()`); `drain_unmatched_events=False` сохраняет unmatched pending events (по умолчанию они удаляются после завершённого хода); `drain_expected=[T, ...]` добавляет app-specific типы в ожидаемый drain (seed/terminal пайплайна и `produces` групп — автоматически); `post_turn(context)` вызывается один раз после schedule и до финального save; `Budget.max_seconds` — **жёсткий** дедлайн хода (отменяет генерацию в полёте); `decisions` — read-only буфер explainability-решений хода |
| `Runtime.request_stop()` / `await ashutdown(timeout=…)` / `in_flight` | graceful shutdown: остановка на границе генерации (`RunOutcome.STOPPED`; текущая генерация доигрывается); `ashutdown` ждёт ход, форс-отменяя по `timeout` |
| `reactifact.runtime.active_runs()` / `cancel_run(run_id)` | read-only снимки активных ходов процесса (`RunInfo`) и точечная отмена — readiness/ops, только внутри процесса |
| `StepInvocation.request` | request-маппинг хода внутри шага (`Runtime.arun(request=…)` / `Chat.stream(request=…)`); пустой, если не задан |
| `Budget`, `RunOutcome`, `RunStats`, `BudgetTracker` | лимиты запуска (`max_runs`/`max_iterations`/`max_seconds`/`max_tool_calls`/`max_tokens`/`max_cost`) и итог/статистика usage (`RunOutcome` включает `budget_time_exceeded` и `stopped`). Лимиты токенов/стоимости считают usage LLM без трейсера; для стоимости нужен инжектированный `Pricer` (`reactifact.pricing`) |
| `Event`, `EventType` | проводной формат «что-то изменилось» — `ARTIFACT_CREATED`/`UPDATED`/`DELETED`/`STALE` |
| `EventHub`, `ProgressEvent` | канал прогресса/announce, который потребляют web-UI |
| `RunEvent` (`reactifact.streaming`) | типизированные события `Runtime.astream_events`: `RunStart`/`GenerationStart`/`AgentStart`/`AgentRetry`/`AgentEnd`/`ToolStart`/`ToolEnd`/`ArtifactWrite`/`Values`/`LLMDelta`/`CustomEvent`/`RunEnd`/`RunFailed`; режимы `custom`/`updates`/`values`/`debug`/`messages` |
| `Scheduler` | политика выбора агента filter → rank → LLM tie-break, вызывается рантаймом на каждой итерации (см. [design notes](../en/design-notes/adaptive.md), пока только на английском) |
| `uncertainty_policy(...)` | собирает встроенную гибридную политику `Scheduler` (filter → rank → LLM tie-break → top-k) |

## Логи (`reactifact.logging`)

| Символ | Роль |
| --- | --- |
| `configure_logging(level="INFO", *, json=False, stream=None)` | включает коррелированные структурные логи в `reactifact.*` — молчит, пока не вызван; `json=True` → по одному JSON-объекту на строку |
| `get_logger(name)` | логгер, подмешивающий в каждый record поля корреляции хода (`run_id`/`session_id`/`generation`/`agent`/`request_id`) |
| `bind(**fields)` | добавляет доменные поля корреляции на блок (`tenant`, `user`, …) |

## Чат-слой (reactifact.chat + reactifact.web)

Обновляетесь с 0.39? В [гайде миграции 0.40](migration-0.40.md) — удалённые
compatibility-алиасы и канонический словарь `Group`.

| Символ | Роль |
| --- | --- |
| `ChatReply` | декларативный terminal reply: `ChatReply(Answer, field="query_id", render=..., extra=..., empty=...)`; `app.chat(reply=ChatReply(...))` убирает ручной `reply(ctx, msg_id)` и позволяет переиспользовать `extra` в `Transcript.state` |
| `ChatMemory` | необязательная ограниченная память для `Chat`; `ChatMemory.from_transcript(transcript, ...)` связывает все типы сообщений, поля независимы: `keep` (обрезать сырой поток), `summarize(resources, previous, stale)`+`summary_type` (растущий дайджест; тип колбэка — `reactifact.chat.SummarizeFn`), `compact_commits` (`Context.compact` — ограничивает историю, не трогая артефакты); `message_types=[UserQuery, Answer]` (или marker-база) ограничивает гетерогенный поток |
| `InvocationStore` (`reactifact.invocation`) | контракт durable claim/replay: `claim_invocation`, `finish_invocation(..., claim_id=)`, `get_invocation`, `delete_invocation`; `SessionStore` его реализует, HTTP-адаптер принимает как `invocations=` |
| `Invocation` | транспорт-нейтральная идентичность запуска: `Invocation.new(idempotency_key=..., scope=...)`; инжектится в шаги по типу, лежит на `RunResult`, принимается `Application`/`Runtime` и `Chat`. С записями `SessionStore` завершённый чат-вызов воспроизводит message id вместо повторного запуска; chat-ключи скоупятся по сессии, а устаревший `running`-claim можно перехватить |
| `Turn` (`recipes.conversation`) | chat-специализация `Invocation`: `Turn.new(session_id, idempotency_key=...)`; передай `turn.invocation` в `Chat.invoke`/`stream` |
| `ChatEvent` | один транспорт-нейтральный фрейм; `kind` — `ChatEventKind` (`session`/`status`/`tool`/`message`), схема интроспектируема; `data` несёт `ProgressEvent.data`, `source_kind` — kind производителя |
| `ChatEventKind` / `ProgressKind` (`reactifact.streaming`) | строковые enum'ы kinds чат-кадров и progress-событий (`run_start`, `status`, `agent`, `tool`, `run_end`); собственные progress-kinds приложения остаются строками |
| `run_message(runtime, text, *, user_message, reply)` | строительный блок хода: создать вход → стримить статусы → терминальный ответ |
| `default_session_state(ctx, user_message)` | универсальный читатель истории (любой артефакт с `.text`) плюс последний pending-вопрос как assistant-сообщение с `waiting: true` |
| `reactifact.contracts.web.create_contracts_router(agents, *, prefix=, title=, username=, password=)` | opt-in FastAPI-роутер: `/contracts` HTML (Wiring-таблица + artifact-first flow + group graph + свёрнутое дерево контрактов), `/api/contracts` JSON (с `wiring`), `/contracts.md` Markdown; `agents` может быть zero-arg фабрикой |
| `install_error_handlers(app, *, extra=…)` | отображает `AuthorizationError`/`GuardrailViolation`/`QuotaExceeded`/`MergeConflict` в JSON-ответы (403/422/429/409) с `{"error": {"code", "message", "request_id", "trace_id"}}`; `extra` добавляет/переопределяет. `create_*_app` ставит его вместе с `install_request_id`. |
| `install_request_id(app)` | middleware, проставляющий `X-Request-ID` (и `request.state.request_id`) в каждом ответе; error envelope переиспользует его и `X-Reactifact-Run-Id`, когда он есть |
| `create_chat_router(assistant, *, event_names=…, forward_kinds=…, payload_shaper=…, done_event=…, error_event=…, heartbeat=…, request_factory=…)` | FastAPI `APIRouter` SSE-контракта (`/api/chat/stream`, `/api/runs/{id}`, `/api/health`) — нужен extra `web`. **Словарь wire-событий настраивается** (переименовать kinds, отфильтровать, изменить payload, добавить терминальный фрейм); `error_event`/`heartbeat` задают кадр ошибки и keep-alive ping'и; `request_factory(request)` строит request-маппинг хода из FastAPI `Request` (ходы с учётом идентичности/ACL); схема событий публикуется в OpenAPI `responses` маршрута |
| `create_pipeline_router(pipeline, *, prefix=, routes_override=, request_factory=, max_iterations=, with_health=, invocations=)` | FastAPI `APIRouter` для типизированного `Application`: `POST /run` (body `seed_type`, response `answer_type`), `POST /stream` (SSE `progress`…`done`/`error`), `GET /health`; валидация/OpenAPI/`/docs` выводятся из моделей пайплайна. `PipelineRoutes` переопределяет пути. `invocations=` включает `Idempotency-Key` на `POST /run`: завершённый run переигрывает сохранённый ответ, running-ключ даёт 409, failed можно повторить, повтор ключа с другим body даёт 422; `/stream` отклоняет заголовок |
| `create_chat_app(chat, *, prefix="/api", routes=, traces=, contracts=True, dependencies=, validate=True)` | готовое FastAPI-приложение для `Chat`: сессии, история, clear, SSE, contracts и traces. `ChatRoutes` даёт DEVOPS-стиль `/chat`, `/chat/stream`, `/chat/history`, `/chat/clear` |
| `create_http_app(pipeline, *, title=, version=, prefix=, traces=, contracts=True, dependencies=, request_factory=, validate=True, gzip=True, invocations=)` | готовое FastAPI-приложение вокруг `Application`: pipeline-роутер + contracts-страница + trace dashboard + error handlers; `validate=True` падает на старте при разорванном контракте; `dependencies=` применяется ко всем роутерам |
| `reactifact.web.sse(event, data, *, id=, retry=)` · `SSEEvent(event, data, id=, retry=)` | один SSE-фрейм; `SSEEvent` — транспорт-нейтральный dataclass, который отдаёт продюсер |
| `reactifact.web.sse_stream(events, *, heartbeat=15.0)` · `create_sse_response(events, *, heartbeat=, error_event=, done_event=, headers=, **kwargs)` | кодирует поток `SSEEvent` с keep-alive `: ping` (медленный продюсер не отменяется); обёртка FastAPI `StreamingResponse` превращает падение продюсера в один `error`-кадр (`code`/`message`), завершает `done` и считает отключение клиента отменой, а не ошибкой |

## Визуализация (reactifact.viz + python -m reactifact)

| Символ | Роль |
| --- | --- |
| `blueprint(agents)` | статическая карта consumes/produces как Mermaid `flowchart` |
| `context_to_mermaid(context)` | живой граф провенанса контекста (артефакты + связи) |
| `trace_to_mermaid(trace)` | один запуск как Mermaid `sequenceDiagram` |
| `python -m reactifact graph\|context\|trace` | CLI, печатающий диаграммы в stdout |
| `reactifact new agent` / `new app` / `dev` / `doctor` | CLI: one-file минимальный Pipeline / встроенный FastAPI-шаблон / запуск ASGI-приложения с reload и URL contracts+traces / проверка settings и границ |
| `reactifact run` / `trace` | CLI: запуск Pipeline с записью в `.reactifact/traces.db` по умолчанию (`--no-trace` отключает), затем рендер последнего трейса без указания пути |
| `reactifact daemon <pipeline> --seed func` | CLI: запуск Pipeline по `--interval`; `--run-once`, `--max-ticks`, `--trace`/`--no-trace` |
| `trace_provenance_to_mermaid(trace, *, max_nodes=, max_edges=)` | граф доказательств запуска (записанные артефакты + рёбра `patch.link`); длинные id сокращаются, дашборд ограничивает узлы/рёбра |

## Replay (reactifact.replay, §55)

| Символ | Роль |
| --- | --- |
| `ReplayLLM(recording, mode="record"\|"replay", inner=…)` | записывает каждый LLM-вызов в JSONL или воспроизводит их точно; `ReplayMiss` при расхождении |
| `RecordingToolRecorder` / `ReplayToolRecorder` | JSONL record/replay для tool-вызовов (имя + точные args + output/exception), покрывает и прямой `tool.execute`, и `execute_tool`; `ReplayMiss` на незаписанный вызов |
| `ReplayMiss` | воспроизводимый вызов не совпал с записью |
| `Runtime.replay_run(llm_recording=, tool_recording=, model=, save=False)` | временно ставит replay-обёртки, прогоняет обычный ход, восстанавливает resources; `save=False` отцепляет сессию |
| `verify_run(build, *, recording=None, repeat=2)` | прогоняет `build(resources) -> Context` `repeat` раз под записанной моделью **и** строгими id (`counter_ids`), возвращает `ReproReport`; `ok=False`, если `context_hash` разошёлся (реальная недетерминированность) |
| `counter_ids()` | детерминированный `id_factory` (`Model:0000`, `Model:0001`, …) для `RuntimeResources(id_factory=…)` — делает артефакты без явного id воспроизводимыми |
| `replay_context(store, session_id, version=None)` | восстанавливает состояние сохранённой сессии на коммите |
| `replay_summary(context)` | компактная сводка состояния для CLI `replay` — включает `dispatched_actions` / `pending_actions` / `failed_actions` (replay никогда их не пере-отправляет) |

## Ветвление (reactifact.context + reactifact.branching, §39-§40)

| Символ | Роль |
| --- | --- |
| `Context.branch(name="")` | форкает изолированную копию; фиксирует снимок базы для трёхстороннего слияния |
| `Context.merge(other, message=…, policies=…)` | атомарное трёхстороннее слияние; `MergeConflict` при разошедшихся артефактах, если их не разрешает per-type `MergePolicy` |
| `MergeConflict` | бросается, когда обе стороны изменили артефакт по-разному после форка |
| `MergePolicy` (`reactifact.branching`) | callable `(target_data, other_data) -> merged_data`, передаётся по типу модели в `Context.merge`; по умолчанию — fail-loud |
| `BranchStore(KVBackend)` | хранит ветки как `branch:<session>:<name>` поверх KV-бэкенда |
| `python -m reactifact branch …` | CLI: `list` / `save` / `merge` |

## Оценка (reactifact.eval, §56)

| Символ | Роль |
| --- | --- |
| `run_suite(cases, metrics)` / `run_case(case, metrics)` | выполнить кейсы и скорить итоговые контексты |
| `EvalCase` / `EvalResult` / `EvalReport` / `Metric` | структуры кейс/скор/отчёт (`overall()`, `aggregate()`, `passed()`, `render()`, `to_dict()`) |
| `core_metrics` | четыре не генеративные метрики (answer/provenance/evidence/claim) |
| `answer_coverage()` · `calculation_correctness(values=…)` · `source_coverage()` · `confidence_calibration()` | фабрики с грёд-трусом (skip при отсутствии `expected`) |
| `Dataset` / `Example` | версионируемые примеры (`from_file`/`from_list`, `.json`/`.jsonl`, content-hash `version`) |
| `evaluate(dataset, target, evaluators, *, extract=…, summary=…, max_concurrency=…, on_result=…)` / `aevaluate` | прогон target по каждому примеру со скорингом; `target` возвращает `Context`, `ScenarioResult`, mapping выходов или `RunResult`; `on_result(result)` отдаёт каждый посчитанный `EvalResult` (при конкурентности — в порядке завершения) |
| `ResultCallback` | type alias `Callable[[EvalResult], None]` для прогресс-хука `on_result` |
| `from_metric(name, metric_fn)` | обернуть метрику скоринга в `Evaluator` |
| `trajectory_match(mode, *, steps=…, reference_key=…)` | сопоставить путь прогона (`strict`/`unordered`/`subset`/`superset`) по `agents`/`events`/`reads`/`writes` |
| `llm_judge(llm, *, instructions, …)` · `judge_correctness` · `judge_relevance` · `judge_faithfulness` | эвалуаторы LLM-as-judge (`continuous`/`choices`/`include_reference`) |
| `summary_pass_rate(threshold)` / `summary_mean(key)` · `assert_eval(report, …)` | агрегаторы по сюиту и CI-гейт |
| `OnlineEvaluator(store, config, metrics=, on_report=)` · `online_evaluate(store, config, metrics=)` · `OnlineEvalConfig` | оценка живых прогонов из `TraceStore`; `run_once()` / `run_forever(interval)` |
| `trace_source()` · `context_source(run_fn)` · `output_present(key)` · `no_errors()` | что оценивать: сам трейс, восстановленный `Context`, выводы, спаны |
| `create_online_eval_router(evaluator)` | FastAPI-роутер: `POST /api/evals/run`, `GET /api/evals/report`, `GET /api/evals/summary` |
| `python -m reactifact eval <traces.db>` | CLI: online-оценка прогонов (теги результатов, `--evaluators trace\|judge\|all`) |
| `python -m reactifact check <pipeline>` | CLI-гейт: контракты + модули `@scenario` + `Dataset`-оценка (`--scenarios`, `--evals`, `--gate`, `--overall`) |

## Структурный вывод

| Символ | Роль |
| --- | --- |
| `structured_llm(llm, schema, *, system, user, attempts=…, validate=…, repair=…, prompt_hash=…, on_error=…)` / `llm.structured(...)` | один структурный вызов; `None` при честном сбое; `validate(model)->bool` добавляет домен-проверку, повторяемую как parse-сбой; `repair(invalid_or_None, last_reply)->str` даёт инструкцию для повтора; `on_error(reason, exc)` (`"no_provider"`\|`"provider_error"`\|`"parse_error"`\|`"validation_error"`) — понять *почему*, не меняя контракт `None` |
| `json_schema_llm(llm, json_schema, *, user, validate=…, repair=…, …)` / `llm.structured_json(...)` | структурный вывод по собственной JSON Schema (dict или JSON-строка), возвращает обычный `dict`; те же хуки повтора `validate`/`repair`, что у `structured_llm` |
| `StructuredLLM(schema, *, system=…, attempts=…, on_error=…)` | переиспользуемый экземпляр; `.call(llm, user)` |
| `llm_reply(llm, *, system, user, attempts=…, on_error=…)` / `llm.reply(...)` | обычный (неструктурный) вызов → `str` или `None` (под капотом схема с одним полем) |
| `parse_structured` | допускающий JSON→модель парсер, используемый внутри |

## Промпты (reactifact.prompts, §68)

| Символ | Роль |
| --- | --- |
| `PromptTemplate(template, *, defaults=…)` | строгий рендер `{var}`: объявленные `variables`/`required_variables`, `KeyError` при нехватке, поля атрибутов модели (`{question.text}`), `.partial(**defaults)` для вариантов; подставляются **только placeholder'ы-идентификаторы** — литеральный JSON `{"name": …}` / `{}` в промпте остаётся как есть, без экранирования. Чтобы подставить placeholder внутрь JSON-объекта, удвойте внешние скобки объекта: `{{"answer": "{answer}"}}`. Неизвестные `!conversion` и вложенные format spec отклоняются; `.hash` покрывает шаблон и его defaults |
| `MessagesPrompt([(role, template), …], *, defaults=…)` | рендерит чат-последовательность в `list[Message]`; строки могут быть строками или переиспользуемыми `PromptTemplate`, `defaults` — общий fallback (defaults строки побеждают); `.hash` покрывает все строки и их defaults |
| `PromptSequence([part, …], *, separator="\n\n", defaults=…)` | склеивает несколько строк/`PromptTemplate` в один текст; пустые секции пропускаются, `.required_variables`/`.hash` покрывают упорядоченные части и separator |
| `PromptPair(system, user, *, defaults=…)` | переиспользуемая пара system/user (строки, `PromptTemplate` или `PromptSequence`); `.render(...)` возвращает `RenderedPrompt` с `.system`/`.user`/`.prompt_hash`, `.as_kwargs()` передаётся в `structured_llm`/`llm_reply` |

## Источники (reactifact.sources)

| Символ | Роль |
| --- | --- |
| `Source` | ABC: `asearch(query, limit)` → list[SourceRef] |
| `SourceRef` | общий атомарный результат поиска (ранжирован, скоуп, стабильный id) |
| `FileSystemSource` | поиск по ключевым словам по локальным файлам |
| `CSVSource` | детерминированный поиск по каталогу/таблице |
| `WebSource` | открытие ресурсов + ленивое разрешение удалённых документов |

## Провайдеры (reactifact.providers)

Каждый провайдер лениво создаёт `httpx.AsyncClient` и **перепривязывает его к
текущему event loop**, поэтому один экземпляр провайдера переживает повторные
`asyncio.run(...)` и per-test loop'ы (без `RuntimeError: Event loop is closed`);
`aclose()` закрывает клиент текущего loop. То же — для `WebSource` и
OTLP/Langfuse-приёмников.

| Символ | Роль |
| --- | --- |
| `LLMProvider`, `EmbeddingProvider` | два контракта, с которыми говорит ядро; `LLMProvider` добавляет default-методы `structured`/`structured_json`/`reply`/`chat` (внутри вызывают `complete`, поэтому tracing/budget сохраняются), а `EmbeddingProvider` — `embed_one` |
| `ImageProvider`, `SpeechProvider`, `TranscriberProvider`, `VideoProvider` | медиа-контракты |
| `OpenAICompatProvider`, `OpenAICompatEmbedder` + вендорные фабрики (`openai_llm`, `anthropic_llm`, `deepseek_llm`, `groq_llm`, `mistral_llm`, `openrouter_llm`, `gemini_llm`, `ollama_llm`, `azure_llm`, …) | 20+ чат/эмбеддинг-бэкендов, у всех `retry_attempts=3` и `retry_backoff=0.5` по умолчанию (408/429/5xx/сетевые ошибки, джиттерный экспоненциальный backoff, `Retry-After` с ограничением 60 с — никогда на не-retryable 4xx); стримы ретраятся только до первого чанка |
| `PacedLLM`, `PacedEmbedder` (`reactifact.providers`) | прозрачные обёртки, разносящие старты вызовов по `min_interval` (секунды; `0` выключает); применяются `LLMSpec`/`EmbeddingSpec(min_interval=...)`, работают с любым провайдером |
| `openrouter_embedder`, `openrouter_speech`, `groq_transcriber`, `together_embedder`, `fireworks_embedder`, `qwen_embedder`, `nvidia_embedder` | эмбеддинги/TTS/STT для вендоров, чьи не-чат эндпоинты подтверждённо OpenAI-совместимы (см. [providers](providers.md)) |
| `LLMSpec(...)` | канонический settings-профиль chat-провайдера: `provider`/`model`/`base_url`/`api_key`/`api_key_env`/`proxy`/`timeout`/`max_tokens`/`retry_attempts`/`retry_backoff`/`min_interval`; `from_mapping(settings, prefix=...)` также принимает алиасы `model_name`, `api_token`, `api_token_env`; `from_env(prefix=...)`, `build()` (`None` + `on_error`), `build_required()` (бросает `ProviderConfigError` с `.reason`), `describe()` (без секретов); provider выводится из base URL, если не задан; положительный `min_interval` оборачивает результат в `PacedLLM` |
| `EmbeddingSpec(...)` | settings-профиль эмбеддингов: `openai`/`mistral`/`openrouter`/`together`/`fireworks`/`qwen`/`nvidia` или `custom`; тот же контракт `from_mapping`/`from_env`/`build`/`build_required`/`describe`, что у `LLMSpec` (включая алиасы и `retry_backoff`/`min_interval`), с опциональным inference provider по `base_url`; положительный `min_interval` оборачивает результат в `PacedEmbedder` |
| `Message`, `Role` | одно chat-сообщение; `role` — закрытый `Literal` + фабрики `Message.system/user/assistant/tool` |
| `LLMRequest` | одна генерация: `messages` + `temperature`/`max_tokens`/`response_format`/`stop`/`headers`/`extra` — `None` = дефолт провайдера (вызов перекрывает провайдера, провайдер `None` = поле не отправляется); `headers` — HTTP-заголовки вызова и часть ключа `CachingLLM`; `extra` — провайдер-специфичные поля payload (`model` перекрывает модель) |
| `LLMResponse`, `LLMResponseChunk` | результат одной генерации / один поточный чанк (`text`, опциональные `finish_reason` и `usage`), возвращаемые провайдером |
| `*_from_env(**overrides)` | low-level подключение из `.env`; возвращает `None`, если не настроено |
| `CachingLLM`, `KVCache` (`reactifact.cache`) | точный кэш `complete()`, ключ включает model/messages/опции/headers/extra: повторный запрос отвечается без провайдера (`cache=` — для персистентности), хит не списывается бюджетом; не семантический, `stream()` не кэшируется |
| `RouterLLM`, `retryable_only` (`reactifact.routing`) | failover провайдеров: пробует по порядку, переходит при сбое (`should_fallback=`/`on_fallback=`); `complete()` всегда, `stream()` только до первого чанка |
| `from_env(**overrides)` | demo-shortcut, не settings-слой: сперва `OPENROUTER_API_KEY`, иначе `OPENAI_BASE_URL`, иначе `None`; для приложений используйте `LLMSpec` |
| `FakeLLM`, `FakeEmbedder`, `ScriptedLLM`/`QueueLLM` | детерминированные заглушки для тестов/демо; `ScriptedLLM(responses=[...], raw=True)` отдаёт OpenAI-тела (включая `tool_calls`) для многораундовых циклов |

## Рецепты (reactifact.recipes)

| Символ | Роль |
| --- | --- |
| `llm_step(system, *, consumes, produces, prompt=, name=, attempts=2, temperature=, max_tokens=, provenance=)` | настоящий `Step` для одного структурированного вызова LLM: типизированный вход → `structured_llm` → типизированный выход, стабильный id через `create_once_from`, провенанс `derived_from`, честный `None`; подключается через `Pipeline.on(...)` |
| `find(inputs, Model)` / `find_all(inputs, Model)` / `correlation_id_of(artifact, field, owner=)` | типизированный поиск в `inputs` шага; `correlation_id_of` достаёт ключ цикла (или id артефакта для owner-типа) |
| `search_sources(context, query, owner_id, …)` / `fan_out_sources(…, as_artifacts=False, effects=)` | `search_sources` — чистый поиск (ранжированные refs); `fan_out_sources` дополнительно пишет create-or-refresh refs (`source_ref_id`) в эффект-слот (или явный `effects=`) |
| `materialize_doc(context, ref, doc_factory=None, *, doc_type=, refresh=, on_error=, relation=, effects=)` | ленивый реф → документ с провенансом; принимает артефакт, `SourceRef` или handle; `effects=` задаёт явный слот |
| `StatusMachine` / `StatusState` | детерминированный жизненный цикл артефакта: прямой `StatusMachine(...)`, `from_funcs(...)` или subclass; `next_status(state)` по входам, отфильтрованным по ключу (`all`/`any`/`latest`), переопределяемый `owner_key`, опциональный `select=`, `terminal`, `on_transition` |
| `EphemeralCleanup` / `PrefixedEphemeralCleanup` | id-based cleanup: `select=` по умолчанию `Select.on_create(artifact_type)`, `produces=()`, опциональный `deletes=`; `PrefixedEphemeralCleanup` выводит id из `scratch_prefixes` |
| `ScopedCleanup` | реагирует на терминальный артефакт и удаляет scratch-типы в том же `scope`; объявляет `produces=()` и реальные `deletes=(...)` |
| `CleanupPlan` | один cleanup-шаг для гибрида `scoped=(types...)` и `keyed=(ArtifactKey...)`; объявляет реальные `deletes=(...)` |
| `CleanupStep` | типизированная база для delete-only cleanup-шагов (`Step`) |
| `KeyedCleanup` | реагирует на терминальный `ArtifactKey` и удаляет scratch-артефакты по их производным stable id; объявляет `produces=()` и реальные `deletes=(...)` |
| `SeedRequest(identity_type, query_type, *, id, build=…, request_key=…, select=…)` | per-request значение → артефакт: `build(query, request)` или сырой `request[request_key]`, `id` — строка/`ArtifactKey`/callable; по умолчанию `Select.on_create(query_type)` |
| `TurnContext` / `TurnContextStep` / `TurnFacts` | один готовый к потреблению артефакт на пользовательский ход (`query_id`/`turn_id`, текущий/предыдущий запрос, ограниченные `history` и `previous_history`, digest, follow-up); `include_current=False` исключает текущее сообщение из `history`; `TurnContextStep[Payload, Assistant]` generic по payload и предыдущему assistant-артефакту, `build(facts: TurnFacts[Assistant])` маппит доменный контекст без чтения `Context`; `id_prefix=`/`id_of(facts)` настраивают id хода, `cleanup(terminal, scope=...)` возвращает `CleanupPlan`, `scratch=True` включает warning о неубранном scratch |
| `WindowSummarizer(message_type, artifact_type, summarize=…, build=…)` | периодические чекпоинты окна диалога, идемпотентны по числу сообщений; `message_type` может быть последовательностью типов; `summarize(resources, history)`. Не комбинируйте с `WindowPruner` (prune останавливает cadence по счётчику); для ограниченного raw-окна используйте `RollingDigestSummarizer` |
| `WindowPruner(message_type, keep=…)` | удаляет сообщения старше окна; полезен и сам по себе; `message_type` может быть последовательностью типов. Не комбинируйте с `WindowSummarizer`; fold + prune — это `RollingDigestSummarizer` |
| `RollingDigestSummarizer(..., select=…)` | fold + prune с явным wake/read-контрактом; `summarize(resources, previous, stale)`; `select` нужен для standalone-шага (или привяжите шаг через `Group`) |
| `Conversation` / `ConversationMessage` / `create_turn` / `transcript` | многоходовой разговор, обобщённый над моделью сообщения (вашей или дефолтной `ConversationMessage`): добавлять ходы (`add`/`create_turn`/`add_effect`), рендерить поток в провайдерские `Message` (хелперы `turn_count` / `conversation_state`) |
| `Transcript` / `MessageSpec` / `TranscriptEntry` | read-only view для приложений с *разными* типами на стороны (`MessageSpec(Question, "user")`, `MessageSpec(FinalResponse, "assistant", render=…)`): сливает типизированные ходы по ролям в один `Message`-список (`messages` / `state`), а `entries()` возвращает упорядоченные пары `TranscriptEntry(spec, artifact)` |
| `llm_summarizer(system=…)` | строит колбэк `WindowSummarizer(summarize=…)` из системного промпта через `llm_reply` |
| `run_tool_loop(context, *, system=None, user=None, messages=None, tools, max_rounds=…, parallel=True, mandatory=…, max_observation_chars=…, redact_tool_outputs=False, redact_output=…, retry_tool_errors=False, tool_retry_attempts=2, tool_retry_delay=0.5, parse_calls=…, fallback=…, on_tool_calls=…, on_event=…)` | opt-in цикл native tool-calling поверх `reactifact.tools.native`: ограниченные раунды, параллельное выполнение тулов, дожим обязательного тула, форсированный финальный ответ; соблюдает `Budget` хода (`max_tool_calls`, `max_seconds`, токены/стоимость); ограничивает наблюдения (`max_observation_chars`), опционально редактирует их через `resources.redactor` или source-aware `redact_output(ctx, call, text)`, повторяет `ToolError(retryable=True)` при `retry_tool_errors=True`, принимает готовый `messages=`-транскрипт (или `system=`/`user=`), `parse_calls`-кодек (например, текстовый DSML), `fallback` для markup-ответов, round-callback `on_tool_calls` и `on_event`-хук для стриминга; возвращает `ToolLoopResult` (текст, транскрипт, `ToolObservation`, `stop_reason`/`error`) |
| `native_complete(source, *, messages, tools=…, temperature=, max_tokens=)` | один native tool-calling ход (OpenAI-совместимый wire-формат); `source` — `Context`, `RuntimeResources`, `LLMProvider` или `None`. Возвращает `None` без провайдера/при ошибке; `run_tool_loop` оборачивает его для нескольких раундов. Нативные tool API Anthropic/Gemini не замаплены — используйте JSON `ToolUse`. |
| `looks_like_tool_markup(text)` / `parse_textual_tool_calls(text)` / `parse_tool_calls_with_textual(response)` | opt-in хелперы для провайдеров, отдающих DSML/Hermes/XML-разметку вместо native `tool_calls`; последний передаётся как `run_tool_loop(parse_calls=…)` |
| `Approval` / `ApprovalIntent` / `ApprovalDecision` | типизированный yes/no; результат классификатора (`approve`/`reject`/`conditional`/`ambiguous` + confidence); долговечное решение с `allows(min_confidence=0.8)` и `policy_hash` |
| `ApprovalPolicy` | один объект для промпта и словаря: `threshold`, `system`, `instructions`, `examples`, фразы/маркеры, optional `prompt_builder`; `prompt()` и `policy_hash` |
| `ApprovalFlow` | готовый список шагов, скрывающий `InterpretApproval` + `ClarifyApproval`; передайте `steps=[YourAction()]` и распакуйте: `Pipeline().on(PendingQuestion, Group(steps=[AskApproval(), *ApprovalFlow(steps=[Action()])], name="approval"))` |
| `classify_approval(llm, question, *, policy=…)` | typed answer → детерминированный парсер → `structured_llm` fallback; низкая уверенность/условия/ошибки становятся ambiguous, никогда не approve |
| `InterpretApproval` / `ClarifyApproval` | шаги: answered `PendingQuestion` → связанный `ApprovalDecision`; ambiguous/conditional → один typed follow-up `PendingQuestion` (схема `Approval`) |

## Хелперы текста и отката (reactifact.recipes)

| Символ | Роль |
| --- | --- |
| `keyword_score(text, query, *, stopwords=EN_STOPWORDS, use_stems=False)` | детерминированный скоринг покрытия запроса (EN/RU) |
| `stem_words(text)` / `stem(word)` | стемминг русско-английских токенов без эмбеддингов |
| `EN_STOPWORDS` | набор английских стоп-слов по умолчанию |
| `changed_fields(old, new, *, ignore=())` | какие поля реально изменились (новый `None` — не изменение) |
| `earliest_stage(changed, *, field_stages, order)` | первая затронутая изменение стадия (change → rebuild) |
| `downstream_fields(target, *, field_stages, order)` | поля, которые сбрасывать при пересборке со стадии |

## Сессии, чекпоинты, трейсинг

| Символ | Роль |
| --- | --- |
| `Session`, `SessionView`, `SessionStore` | `SessionView` — read-only представление для тестов/диагностики из `Chat.session()`; `SessionStore` — долгоживущая память чата между запросами; `SessionStore(backend, compact_every=N)` ограничивает append-журнал (примерно каждые N сохранений снапшот перезаписывается); `invocation_stale_after=` (по умолчанию 600с) позволяет перехватить `running`-claim упавшего воркера; `store.checkpoints(id)` перечисляет историю, `store.fork(id, new_id=…, at=…)` создаёт новую сессию из чекпоинта; `finish_invocation(key, record, claim_id=…)` пишет завершение только для текущего claim |
| `KVBackend`, `FileKVBackend`, `SQLiteKVBackend`, `PostgreSQLKVBackend` | key/value чекпоинты под сессии (`pg` extra для Postgres) — async-native: файловый I/O уходит в отдельный поток, SQLite/Postgres держат одно постоянное соединение (WAL + busy_timeout у SQLite) под `asyncio.Lock`; `set_if_absent(key, data)` — нативный атомарный create для memory/file/SQLite/Postgres (fallback — read-then-set); SQLite/Postgres также реализуют `AppendBackend` (снапшот + append-only журнал коммитов, сохранение пишет только новые коммиты) |
| `CheckpointBackend`, `FileBackend`, `SQLiteBackend` | чекпоинты всего контекста |
| `Tracer`, `CompositeTracer`, `AgentSpan`, `AgentContract`, `RunTrace`, `Decision`, `LLMCall`, `OperationRun`, `StepRun`, `ToolRun`, `TraceStore`, `instrument_embedder`, `instrument_indexer` | примитивы трейсинга (async-приёмники: `export`/`query`/`get`/`sessions`; `AgentSpan.started_at` питает таймлайн дашборда; `AgentSpan.event_artifact_type`/`event_artifact_id` — артефакт-триггер, `AgentSpan.contract` — объявленные consumes/produces/tools/priority, `AgentSpan.produces` — отработавшие `StepRun`, `AgentSpan.tools` — `ToolRun`, а `AgentSpan.operations` — вложенные `OperationRun` (`id`/`parent_id`/`depth`); `RunTrace.decisions` хранит причины guard/missing-input/stage/event-unmatched (с redaction); `RunTrace.invocation_id`/`invocation_scope`/`idempotency_key` связывают run с invocation; `get(span_limit=…, span_offset=…)` постранично читает большой run и отдаёт `span_total`/`has_more_spans`/`trace_truncated`; оба стора умеют `delete_run`/`delete_session`) |
| `TraceLimits` | write-time лимиты трейса для `Tracer(..., limits=TraceLimits(max_spans=5000, max_refs_per_span=50, max_llm_calls_per_span=20, max_data_chars=None, max_decisions=1000))`; `max_data_chars=None` не обрезает текст трейса; отброшенные данные помечают трейс `trace_truncated` |
| `TraceColumn` | настраиваемая колонка таблицы из артефактов для `create_trace_router(store, columns=[…])`: `label`, `field` (точечный путь, список→первый), `agent`, `type` (класс или имя), `direction` read/write/any, `index`, `scope` run/session, `default` |
| `Tag`, `TagAssignment`, `TraceAnnotator`, `TraceStoreProtocol` | аннотации ревьюера: словарь тегов (`Tag`) и теги+заметки на run (`TagAssignment`, `RunTrace.annotations`); сторы дают `list_tags`/`tag_runs`/`untag_runs`/`rename_tag`/`set_tag_color`/`delete_tag` |
| `LangfuseTracer`, `OTLPTracer`, `PostgresStore` | внешние приёмники трейсов — `OTLPTracer` вендор-нейтральный (GenAI semconv, любой OTLP/HTTP-коллектор), `LangfuseTracer` заточен под Langfuse, Postgres поддерживает async чтение+запись и полный annotation API; дашборд (`create_trace_router`) принимает любой `TraceStoreProtocol` (SQLite или Postgres) |
| `create_trace_router(store, *, scope=None, max_detail_spans=500, max_mermaid_spans=200, max_mermaid_nodes=120, max_mermaid_edges=240, max_concurrent_reads=2)` (`reactifact.tracing.web`) | FastAPI-роутер дашборда: страницы list/detail/sessions, tag facets + filtering, bulk tagging, управление словарём тегов, URL-synced + saved views, sortable table, Tree/Timeline run view, in-trace search, raw JSON, JSON export; `scope=` привязывает роутер к одному workspace (list/export/sessions фильтруются; detail/children/tags/diagram/delete отдают 404 на чужой id), `None` — прежний unscoped/admin-режим; detail/diagram ограничены и ленивые, `DELETE /api/traces/{id}` / `DELETE /api/sessions/{id}` удаляют run/сессию; страницы prefix-aware (работают под `include_router(prefix=…)`/ASGI `root_path`) |
| `Workspace(prefix, app, *, chat=, workspace_id=, routes=, chat_routes=, dependencies=, request_factory=, chat_request_factory=, contracts=True)` · `AdminRoutes(prefix="/admin", *, dependencies=, username=, password=)` · `create_workspace_app(workspaces, *, traces=, admin=, …)` (`reactifact.web`) | монтирует несколько `Application` в одно FastAPI-приложение: каждому `prefix + "/api"` для pipeline/chat и `prefix` для его scoped traces/contracts; все дашборды читают один общий `TraceStore`/`PostgresStore`, отфильтрованный по `workspace_id`; `admin=` добавляет unscoped `/admin/traces` и требует auth |
| `Metrics`, `MetricsTracer`, `create_metrics_router` (`reactifact.metrics`) | Prometheus-метрики без зависимостей: счётчики/гистограммы (`runs_total`, `agent_runs_total`, `llm_calls_total`, `llm_tokens_total`, `llm_cost_total`, `artifacts_written_total`, `relations_total`, латентности…) из трейс-хука; `render()` выдаёт text exposition, `create_metrics_router` отдаёт `GET /metrics`. `RuntimeResources(metrics=…)` открывает тот же sink шагам (по умолчанию no-op) |

## Trust & safety (reactifact.guardrails / reactifact.authz / reactifact.quota, §57)

| Символ | Роль |
| --- | --- |
| `GuardrailPolicy` · `PIIGuardrail` · `InjectionGuardrail` · `DenyListGuardrail` · `SizeGuardrail` · `PatternGuardrail` · `GuardrailViolation` | проверки на границе артефактов для данных от агентов; `on_violation="block"|"flag"`, редактирование PII через любой `Redactor` |
| `Principal` · `PermissionPolicy` · `Access` · `AuthorizationError` | authz по capabilities на `run` / `create` / `update` / `delete` / `execute`; инжектите `access: Access` и используйте `access.can(...)`/`access.require(...)`, не получая весь `RuntimeResources` |
| `Quota` · `QuotaTracker` · `QuotaLLM` · `QuotaExceeded` | межходовые лимиты токенов/стоимости/вызовов на principal (`RunOutcome.QUOTA_EXCEEDED`) |
| `RuntimeResources(principal=, authorizer=, guardrails=, quota=)` · `resources.authorize`/`require_authorized`/`access`/`quota_key` | опциональная обвязка; по умолчанию выключено |

## Тестирование (reactifact.testing, §56)

| Символ | Роль |
| --- | --- |
| `ScenarioLab(application)`, `Scenario` | scenario-харнесс поверх `Application`: посев артефактов, прогон приложения, ассерты (артефакты/тулы/путь/отношения/llm/ошибки/события), `mode=` live/record/replay, `on_event=` стримит `ScenarioEvent` (ошибки агентов/тулов) во время прогона. Инъекция сбоев **и заглушек**: `fail`/`stub_tool` (тулы) и `fail_resource`/`stub_resource` (любой ресурс по строковому имени или типизированному `Type`/`ResourceKey`), у каждого `times`/`when`/`delay`; у `stub_resource` — `returns`/`side_effect`. `run_sync`/`turn_sync` повторяют async-API для обычных тестов |
| группы ассертов `ScenarioResult`, `Scenario` | `result.artifacts(Type)` (`.linked(relation, Type)` для провенанса), `result.relations` (`has`/`none`/`count`/`outgoing`/`incoming`), `result.tools`, `result.path`, `result.llm`, `result.errors`, `result.events`. `result.explain()` выводит весь прогон |
| `ScenarioReport`, `ScenarioResult.report`, `Scenario.report` | итоги хода (или агрегат по многоходовому scenario): `llm_calls`, `tool_calls`, `operations`/`embedding_calls`/`index_calls`/`retrieval_calls`, `prompt_tokens`/`completion_tokens`/`total_tokens`, `spans`, `agents`, `errors`, `outcomes`, с `to_dict()` и `render()`. `result.llm` даёт `prompt_tokens`/`completion_tokens`/`tokens`, а `result.operations` — ассерты по embedding/index/retrieval |
| `current_result()` | последний `ScenarioResult`, произведённый этой задачей — чтобы инструменты (CLI) могли показать состояние прогона, когда падает более поздний ассерт |
| `capture(context, *, trace=…)`, `assert_golden(context, golden, *, trace=…)`, `assert_golden_file(context, path, *, trace=…, update=…)` | заморозка/сверка `GoldenRun`; файловый вариант **заводит** снапшот, если его нет (или `update`/`$REACTIFACT_GOLDEN_UPDATE`), а `ScenarioResult.assert_golden(path)`/`Scenario.assert_golden(path)` — обёртки над ним |
| `replay_resources(recording, *, base=…)` | `RuntimeResources`, чей llm реплеит запись — офлайн-регресс на реальном прогоне |
| `reactifact.testing.pytest_plugin` | opt-in pytest-плагин (`pytest_plugins = ["reactifact.testing.pytest_plugin"]`): гоняет `async def`-сценарии без pytest-asyncio, превращает `ScenarioSkip` в skip, даёт фикстуру-фабрику `scenario_lab(application)` |

## MCP (reactifact.mcp, extra `mcp`)

| Символ | Роль |
| --- | --- |
| `mcp_stdio_tools(command, args)`, `mcp_http_tools(url)` | подключение к MCP-серверу, отдаёт его инструменты как `list[Tool]` |
| `mcp_tools(session)`, `MCPTool` | обернуть инструменты существующей `mcp.ClientSession` |
| `oauth_client_credentials(server_url, client_id=, client_secret=, issuer=)`, `InMemoryTokenStorage` | значение `auth=` для `mcp_http_tools` — grant `client_credentials` OAuth (machine-to-machine, без браузера и согласия человека) |
| `create_mcp_server(tools, context=...)` | отдать `Tool` (и, с `context=`, артефакты `Context`) как `mcp.server.mcpserver.MCPServer` |