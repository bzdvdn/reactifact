# Примеры

В `examples/` живёт двадцать три запускаемых примера (в репозитории, не в пайплайне
сборки). Большинство — полноценные приложения; `tour` изолирует примитивы. Это
эталонные реализации
[рецептов](recipes.md), [паттернов](patterns.md) и
[port-матрицы](port-matrix.md) — канонические примеры выставляют публичный пакет `agents/`
(один агент на capability) + тонкие `web.py`/`chat.py`/`main.py`; общая сборка чата — в `assistant.py`; приватные стадии
multi-step агента лежат рядом с агентом.

Все демо работают **и с ключами API, и без них**: настройте `.env` (скопируйте
`.env.example`) ради LLM/эмбеддера/изображений — или оставьте фолбэк на
детерминированный демо-режим.

Чат-демо с сессиями (`knowledge`, `devops`, `repair`) строят свой web-слой на
каноническом контракте `reactifact.chat` + `reactifact.web` — каждое поставляет
только доменные хуки (агенты, входная модель, терминальный ответ), а
SSE-транспорт и сохранение сессий берёт из фреймворка.

## Чему учит каждый пример

| Пример | Чему учит | Форма |
| --- | --- | --- |
| `starter_app` | минимальное FastAPI-приложение на типизированных пайплайнах: `llm_step`, явный RAG, tools, chat | он-рамп; без auth/settings |
| `crew` | CrewAI-style support crew, портированный на типизированные реактивные шаги (детерминированная политика + опциональный LLM) | migration reference |
| `knowledge` | multi-source RAG, evidence и детерминированный расчёт по CSV | доменное web-приложение |
| `knowledge_base` | connector → chunks → index, инкрементальное состояние, hybrid query | ingestion/CLI |
| `knowledge_formats` | извлечение XLSX/PPTX/XML, хранилища GCS/Azure, ledger заданий, `knowledge sync` / `jobs`, страница `/knowledge` | ingestion/CLI + небольшой web |
| `medic_lab` | конкурирующие гипотезы, скоринг, HITL steering | доменный сервис |
| `devops` | HITL-инструменты с декларативной `DefaultToolPolicy`, authz, per-user memory, трейсы | ближе всего к production; demo auth |
| `support` | типизированный refund-флоу: fan-out/join, детерминированное решение, идемпотентность по бизнес-ключу (SQLite или opt-in `PostgresEffectLedger`), HITL-одобрение, привязанное к решению, pre-committed expectations, audit receipt, вложенные knowledge-трейсы и отдельный сценарий quarantine | CLI + небольшая web-консоль |
| `workspaces` | два LLM-домена, один процесс, общий trace store, scoped-дашборды + admin | эталон композиции |
| `code_review` | детерминированные правила по diff + опциональный LLM, связанный отчёт | CLI/worker |
| `repair` | stage-driven replanning, бюджет, HITL | доменное web-приложение |
| `chat` | минимальный транскрипт + ограниченный `ChatMemory` | офлайн-чат |
| `chat_mcp` | чат-флоу + MCP-сервер в одном FastAPI-приложении: один `TraceStore`, раздельные scope `chat`/`mcp` и дашборды, типизированные колонки `McpToolCall` | эталон композиции |
| `forklab` | `branch`/`merge`, конфликты и политики | CLI/исследование состояния |
| `fintech_audit` | вычисленный воспроизводимый ответ с context hash | CLI/аудируемый пайплайн |
| `outbox` | закоммиченные side effects, retry и replay; опциональный `LedgerOutboxDispatcher` + `EffectLedger` demo | паттерн worker/daemon |
| `repo_agent` | destructive-инструмент за одобрением | CLI/guardrail |
| `masking` | маскирование промпта: плейсхолдеры уходят, оригиналы возвращаются | CLI demo |
| `tool_loop_policy` | доменный subclass `ToolLoop`: guard, сводки, streamed-события | офлайн CLI |
| `tour` | примитивы фреймворка в маленьких сценах | обучение |
| `article_047` | companion статьи 0.47: `flow.chain` / `flow.fanout` / `flow.join` и quarantine queue/disposition | офлайн CLI |
| `reliability_proof` | офлайн-доказательства: provenance + детерминированный replay, outbox redelivery пропускает settled effect, trace → отредактированный regression-сценарий | офлайн CLI |
| `fork_and_diff` | checkpoint → два форка с разным style → структурный diff; общий draft-префикс не перезапускается | офлайн CLI |

Выбирайте пример, ближайший к вашей задаче. Если читать только три — начните
со `starter_app` (минимальный web), `devops` (tools/authz/memory) и
`fintech_audit` (вычисляемый воспроизводимый ответ). Примеры намеренно узкие: у
них **нет** обязательного auth/settings. Production-shape scaffold — это
`reactifact new app|daemon`, а не ещё один пример.

## `starter_app` — копипастибельное веб-приложение на типизированных пайплайнах

**Что показывает:** один FastAPI-процесс, который можно склонировать и
запустить: структурированный вызов (`recipes.llm_step`), RAG на явных шагах
`add_search_sources`/`add_materialize_doc` с провенансом `supported_by`, LLM с тулами
(`create_tool_agent`) и чат с сессиями (`Chat`) — плюс дашборд трасс по всем
запускам. Никакого отдельного фасада: каждый endpoint запускает `Application`
над типизированным графом `Flow`. Провайдер выбирается
`from_env()`: без ключа → офлайн/детерминированные фолбэки (RAG всё равно
отвечает из `knowledge/` с цитатами); `OPENROUTER_API_KEY` → OpenRouter;
`OPENAI_BASE_URL` → любой OpenAI-совместимый эндпоинт. Копируй директорию и
меняй домен.

```bash
uv sync --extra web
uv run python -m examples.starter_app.app      # http://127.0.0.1:8000
```

## `knowledge` — мультиисточниковый чат с доказательствами

**Что показывает:** поиск `add_search_sources` по индексу `reactifact.knowledge`
и структурированному CSV-источнику → ленивую `add_materialize_doc` → извлечение
доказательств → проверку утверждений → ответ с провенансом; детерминированный
CSV-расчёт (`Spreadsheet` → `Calculation`). Веб-приложение также монтирует
`/traces` (агентские запуски с колонками Question/Answer), `/contracts`
(статические consumes/produces/tools) и `/knowledge/` (статус индексации).

```bash
uv run python ./examples/knowledge/web.py    # FastAPI/SSE + трейс-дашборд
uv run python ./examples/knowledge/chat.py   # интерактивный CLI
uv run python -m examples.knowledge.eval    # метрики retrieval без API-ключа
```

![CLI-демо: «сколько всего стоит gpu?» — поиск, расчёт, проверка и ответ с источниками.](../img/knowledge-cli-demo.gif)

Ключевые файлы: `agents/` (planner, search, evidence, calculate, evaluate + общий `FLOW`), `assistant.py` (`FLOW.compile()` → `app.chat()`), `web.py`.

## `knowledge_base` — code-first индексация и поиск

**Что показывает:** опциональный слой `reactifact.knowledge` на реальном
корпусе: `Connector -> RawDocument -> Document -> Chunk -> EmbeddingProvider ->
Index`, инкрементальное состояние `DocStore` и hybrid-поиск (BM25 + RRF). По
умолчанию — SQLite и детерминированный эмбеддер, поэтому всё работает офлайн;
`--qdrant-url` меняет индекс, не меняя пайплайн.

```bash
uv run python examples/knowledge_base/build.py --docs docs/en --query "sources"
uv run python examples/knowledge_base/build.py --docs docs/en --store sqlite
uv run python examples/knowledge_base/build.py --docs docs/en --qdrant-url http://localhost:6333
```

Ключевые файлы: `build.py` (коннектор, сборка пайплайна, запрос). См.
[База знаний](knowledge.md).

## `knowledge_formats` — форматы, хранилища и ledger заданий

**Что показывает:** полный путь индексации 0.38 на одном сгенерированном
корпусе: Markdown, CSV, XLSX, PPTX и XML через `AutoExtractor`; коннектор,
читающий байты, а не только текст; GCS/Azure за тем же registry; общий
`SqliteJobLedger` для `reactifact knowledge sync` / `jobs` и страницы
`/knowledge`; инкрементальное состояние и offload парсинга. Всё работает
офлайн с детерминированным эмбеддером.

```bash
uv run python -m examples.knowledge_formats          # ingest + запрос
uv run python -m examples.knowledge_formats extract  # CCT по форматам
uv run python -m examples.knowledge_formats jobs     # история ledger
uv run python -m examples.knowledge_formats serve    # http://127.0.0.1:8000/knowledge/
```

CLI использует тот же registry:

```bash
uv run reactifact knowledge sync examples.knowledge_formats.pipeline:REGISTRY \
  --source corpus --state .reactifact/knowledge_formats/state.json \
  --jobs-db .reactifact/knowledge_formats/jobs.sqlite3
```

Ключевые файлы: `connector.py` (байты + content types), `pipeline.py`
(`REGISTRY`, пути, `run_ingest`), `main.py`, `web.py`.
`KNOWLEDGE_FORMATS_STORE=gcs|azure` переключает источник без изменения
пайплайна. См. [База знаний](knowledge.md).

## `medic_lab` — лаборатория гипотез

**Что показывает:** один вопрос рождает конкурирующие гипотезы; каждая исследуется
по пулу доказательств; **скорится** по числу подтверждений/опровержений (скор
вычисляется, а не угадывается); HITL-управление через `PendingQuestion`;
честный отчёт при нехватке доказательств; `concurrency_limit` (LLM-агенты = 2,
глобальный лимит = 6).

```bash
uv run python ./examples/medic_lab/main.py    # uvicorn поднимается сам
```

## `devops` — инструментальный агент с HITL

**Что показывает:** `create_tool_agent(..., hitl=True)` + LLM-**роутер инструментов** (маршрутизация —
отдельный структурный шаг, `StructuredLLM`), мутации Kubernetes/GitLab/Ansible с
подтверждением человеком (каждая — необратимая операция, которую LLM не может
выдумать сам); трейс-дашборд на `create_trace_router` и страница
`/contracts`. Плюс слой trust & safety:
`guardrails.py` определяет **кастомный** guardrail (деструктивное изменение
прода требует тикета `CHG-`) и редактирование секретов, подключаемые к
`RuntimeResources` одной строкой — ops-политика блокирует инъекции и
неподтверждённые прод-изменения, редактирует PII/секреты и проверяет сырой ввод.
А ещё он оценивает собственный трафик: `online_eval.py` сэмплирует обслуженные
прогоны из трейс-стора (`trace_source`, кастомные `routed`/`routed_to`), тегирует
прошедшие `eval` / проваленные `eval:failed`, а `web.py` монтирует
`create_online_eval_router` (`POST /api/evals/run`). Две демо-личности
показывают multi-user слой: `admin1` (админ) и `admin2` (аналитик), выбор в UI
уходит заголовком `X-User` (только демо-аутентификация). Каждый запуск получает
`Principal` + `PermissionPolicy` (`policy.py`), поэтому `admin2` может общаться,
пользоваться k8s и GitLab, но получает отказ до старта Ansible-агента.
Долговременная память — per-user (`MemoryStore(namespace="user:<name>")`):
summary отчёта записывается как outbox-`PendingAction` (`remember_later`)
и индексируется уже после коммита отчёта (`MemoryStore.dispatch`), поэтому
упавший ход не оставит висячую запись; recall подмешивается в routing в
следующих сессиях, не копируя историю чата и не попадая в namespace другого
пользователя. Отдельные демо (без LLM и сети):

```bash
uv run python ./examples/devops/web.py      # SSE UI + трейс-дашборд
uv run python ./examples/devops/safety.py   # кастомные guardrails, end-to-end
uv run python ./examples/devops/online_eval.py   # online-eval по прогонам
uv run python ./examples/devops/catalog.py       # прогулка по ToolCatalog (офлайн)
```

Деструктивное одобрение `kubectl_restart` в k8s-агенте — типизированная форма
`RestartApproval` (`approval_schema=` у `create_tool_agent`): веб-UI рисует
поля из `resolution_schema` и отправляет провалидированный объект в
`POST /api/chat/answer` (см. [Chat](chat.md)). Специалисты также передают
`tool_policy=DefaultToolPolicy()`, так что HITL-гейт работает через
декларативный `ToolPolicy` bridge из [Recipes](recipes.md).

## `workspaces` — два LLM-домена с одним trace store

**Что показывает:** `create_workspace_app` монтирует два независимых
`Application` под URL-префиксами, оба пишут в один `TraceStore` (или
`PostgresStore`), а дашборд каждого фильтруется по `workspace_id`:

```text
/research/...          небольшой LLM-чат (один типизированный шаг)
/ops/...               полный devops HITL/tool assistant
/research/traces       только scope="research"
/ops/traces            только scope="ops"
/admin/traces          все scope, opt-in Basic auth
```

`examples/workspaces/web.py` — композиция; `examples/workspaces/research.py` —
минимальный домен; `examples/devops` даёт ops-домен. Один и тот же
`TraceStore` передаётся в `create_workspace_app(traces=...)`, который владеет
им и закрывает его один раз при остановке. `TRACES_DSN` переключает общий sink
на Postgres без изменений в доменном коде.

```bash
uv run python -m examples.workspaces.web    # http://127.0.0.1:8000
```

## `code_review` — детерминированный review-агент

**Что показывает:** unified diff → `ChangedFile` → `FileReview` на файл
(детерминированные правила + опциональный LLM) → `ReviewReport` с Markdown.
Правила ловят `eval`/`exec`, `shell=True`, захардкоженные секреты, bare
`except`, `TODO` и debug `print`; отчёт ссылается на каждый проверенный файл
(`reviewed`). Работает офлайн, без API-ключа.

```bash
python -m examples.code_review.main --demo
git diff | python -m examples.code_review.main
```

## `repair` — перепланирование под бюджет (русский по замыслу)

**Что показывает:** чат и данные каталога намеренно **на русском** — контраст с
другими англоязычными примерами сознателен (локализация — продуктовый вопрос, не
вопрос фреймворка). Поток: сбор фактов → варианты дизайна от LLM → 3 фото-превью
→ план → **детерминированная смета из каталога** → HITL-одобрение → жалоба на
бюджет запускает пересборку с более ранней стадии с откатом через
`_downstream_resets`. Явное детерминировано; LLM — только там, где это
действительно генерация.

Веб-приложение монтирует `/traces` и `/contracts` рядом с чатом.

```bash
uv run python ./examples/repair/web.py
uv run python ./examples/repair/chat.py
```

## `chat` — минимальный одно-модельный многоходовой разговор (офлайн)

**Что показывает:** простую форму multi-turn в ~80 строк — одна модель
сообщения (`ConversationMessage`), которую пишут обе стороны. `Conversation`
записывает ходы (`create_turn`) и рендерит поток (`transcript`/`state`);
`ChatMemory` с `keep=` ограничивает его (`add_window_pruner`) — всё через
`Chat`. Без LLM и API-ключа (отвечает детерминированный echo-агент).
Гетерогенная форма (разные типы на вопрос/ответ) — в примерах
`repair`/`devops`/`knowledge`, через `Transcript`/`MessageSpec` — см.
[Multi-turn и чат](chat.md).

```bash
.venv/bin/python -m examples.chat.main
```

## `chat_mcp` — чат и MCP в одном приложении, разные trace-дашборды

**Что показывает:** FastAPI-процесс, который одновременно обслуживает
типизированный чат-флоу (`POST /api/chat` и канонический `/api/chat/stream`) и
MCP-сервер на `/mcp`. Оба пишут в **один** `TraceStore` через один `Tracer`, но
с разными scope: `chat` через `RunConfig(workspace_id="chat")` и `mcp` через
`MCPTraceContext(scope="mcp")`. У каждой поверхности свой дашборд:

- `/dashboards/chat/traces` — колонки `Question`/`Reply` из чатовых
  артефактов;
- `/dashboards/mcp/traces` — `mcp_columns()` (`McpToolCall` → `MCP tool`),
  один самостоятельный trace на `tools/call` с аргументами, отредактированным
  превью результата и классификацией ошибок.

Дашборды делят store и origin, а `dashboard_id=` разделяет браузерные настройки
колонок и views. LLM и API-ключ не нужны: инструменты и чат-нода ищут по
маленькому in-memory каталогу. Lifespan MCP streamable-HTTP session manager
запускается из lifespan родительского FastAPI-приложения.

```bash
.venv/bin/python -m examples.chat_mcp.app
# http://127.0.0.1:8000/dashboards/chat/traces
# http://127.0.0.1:8000/dashboards/mcp/traces
```

См. [`examples/chat_mcp/README.md`](https://github.com/bzdvdn/reactifact/blob/master/examples/chat_mcp/README.md) — там
минимальный вызов через `mcp_http_client` и заметки по сборке.

## `forklab` — ветвление и слияние (§39-§40)

**Что показывает:** детерминированное исследование альтернативных состояний —
один вопрос, две стратегии исследования на **собственных форках**
(`Context.branch()`); трёхсторонний `merge()`, который либо чисто объединяет,
либо бросает явный `MergeConflict` (§40 — никакого молчаливого выбора);
оценщик слиянного состояния, чей `Answer` связан `supported_by` с находками
**обеих** веток. Полностью офлайн (§67) — дело в семантике состояния, а не в
модели. Флаг `--conflict` демонстрирует цикл «конфликт → политика разрешения».

```bash
uv run python -m examples.forklab.main            # счастливый путь
uv run python -m examples.forklab.main --mermaid  # граф провенанса слияния
uv run python -m examples.forklab.main --conflict # явный MergeConflict + политика
```

![Демо forklab: две стратегии исследуют на отдельных форках и сливаются; конфликтующее изменение вызывает MergeConflict и затем сливается по политике.](../img/forklab-demo.gif)

Тот же паттерн — естественная основа для переписывания `medic_lab`: гипотезы
становятся настоящими форками вместо tag-маршрутизации каналов.

## `fintech_audit` — аудируемый и воспроизводимый ответ

**Что показывает:** финансовый вопрос (*«какова вариация cloud-расходов за Q2
и требует ли политика одобрения?»*) с ответом из CSV транзакций, CSV бюджета и
документа политики. История аудита целиком: цифры считаются на чистом Python
(модель — не источник истины, §67); каждый производный артефакт ссылается на
то, откуда он взялся; `reactifact.audit.build_report` рендерит ответ с
хешем содержимого каждого артефакта и `context_sha256` всего запуска; а
повторный прогон даёт тот же хеш — это и проверяет
`reactifact replay <store> --session <id> --verify <hash>` на сохранённой
сессии. Офлайн, без ключа.

```bash
uv run python -m examples.fintech_audit.main
```

![fintech_audit demo: вариация и её аудит-отчёт, затем проверка воспроизводимости — повторный прогон печатает тот же context hash.](../img/fintech-audit-demo.gif)

См. также [`reactifact/audit.py`](../reference/index.md) (`build_report`,
`context_hash`, `report_to_markdown`) и [Наблюдаемость](observability.md) —
как отправить такой запуск в приёмник с `redactor=`.

## `outbox` — внешние эффекты как закоммиченное состояние

**Что показывает:** контракт outbox в семи детерминированных кейсах: шаг
записывает `Act(...)` вместо I/O; runtime приложения (`app.runtime(ctx, dispatcher=...)`) отправляет
после коммита; повторная деривация, дубли в одном поколении, слитые ветки,
replay, failure→retry и app-owned retry-wrapper сохраняют одну доставку.
Без LLM и сети; фейковый dispatcher делает счётчик видимым.

```bash
uv run python -m examples.outbox.main
```

См. [Outbox в production](durability.md#outbox-in-production) —
at-least-once-контракт и app-owned drain/retry-политика.

```bash
uv run python -m examples.outbox.ledger   # LedgerOutboxDispatcher + EffectLedger
```

`examples/outbox/ledger.py` показывает опциональный бизнес-компаньон:
`LedgerOutboxDispatcher(ledger, execute)` резервирует intent, пишет attempts
(включая `unknown` и receipts), оставляет ошибки pending для retry или явного
reconciliation и пропускает повторную доставку после settled ledger intent
(`PostgresEffectLedger` подключается тем же dispatcher).

## `repo_agent` — destructive-инструмент за одобрением

**Что показывает:** `create_tool_agent(..., hitl=True)`-ассистент по крошечному репозиторию.
`read_file` и `run_tests` выполняются сразу; `git_commit` объявлен
`@tool(destructive=True)`, поэтому runtime превращает решение модели в
`PendingQuestion(kind="approve")` и выполняет коммит только после
`context.resume(...)`. Провайдер scripted, поэтому демо офлайн и
детерминировано.

```bash
uv run python -m examples.repo_agent.main
```

## `masking` — модель анализирует данные, которые не может опознать

**Что показывает:** справочник сотрудников, отправленный через `MaskingLLM`.
Имена, email, телефоны и SSN уходят обратимыми плейсхолдерами
(`[[PERSON:EMP-010]]`), а роль, отдел, проект и зарплата остаются читаемыми —
поэтому модель всё ещё отвечает «кто получает больше всех» и «какой отдел
дороже». Промпт — обычный продакшн-промпт (роль, данные, вопросы); подсказку
про плейсхолдеры добавляет сама обёртка. Показаны оба контракта: свободный
текст `Analysis` (`llm.chat`) и типизированный `Report` (`llm.structured`,
`--json`). Ответ восстанавливается до коммита артефакта, поэтому приложение
никогда не видит токен. Офлайн отвечает stand-in модель по маскированной
таблице; `--live` отправляет тот же запрос в `from_env()` и проверяет только
privacy-инвариант.

```bash
uv run python -m examples.masking
uv run python -m examples.masking --json
uv run python -m examples.masking --live   # OPENROUTER_API_KEY / OPENAI_BASE_URL
```

См. [Trust & safety](safety.md).

## `tool_loop_policy` — доменный subclass `ToolLoop` (офлайн)

**Что показывает:** расширение core `ToolLoop` через хуки: `guard_tool`
блокирует destructive-инструмент с причиной, `summarize_observation` сворачивает
старые наблюдения, `on_event(event)` получает типизированные lifecycle-события
(с round/call id), `on_tool_result` сообщает прогресс по вызовам,
`stream=True` принимает нативные tool-call дельты как типизированные события, а
явный `max_tool_calls` ограничивает выполнения. Scripted-провайдер детерминирован
и не требует ключей или сети; MCP-инструменты из `reactifact.mcp` подключаются
в тот же `tools=`.

```bash
uv run python -m examples.tool_loop_policy
```

## `tour` — примитивы фреймворка в двадцати двух маленьких сценах

**Что показывает:** то, что легко пропустить в большом приложении:
типизированные артефакты с `version_history` / `diff` / `compact`;
типизированные входы с `Latest`, автоматическими read-only входами и
`Consume(..., debounce=True)`; SQLite-сессию, которая переживает перезапуск,
возобновляет pending-событие и реплеит прошлый коммит; опциональный LLM-шаг;
retry агента и per-step дедлайны; schema-backed HITL-вопрос с типизированным
ответом; чекпоинты/форки; типизированные режимы `Runtime.astream_events`;
optimistic-конфликт записи, разрешённый merge-политикой; subflow на изолированном
Context с trace-ссылкой на родительский run; MapReduce fan-out/reduce,
peer-to-peer swarm handoff, tool record/replay через `Runtime.replay_run`, A/B
эксперимент с выбором победителя, typed DI через `ResourceKey` (`Annotated[T, KEY]`),
статическую проверку контрактов, namespaced long-term memory, офлайн
knowledge-пайплайн с hybrid-retrieval и метриками, сцену каталога
инструментов (metadata, ленивые группы, выборочный `load_tools`,
`search_tools`/`invoke_tool`, per-round `tool_selector` и trace с реальным
именем target-инструмента), а также `flow_wiring` (`flow.chain`, `flow.fanout`,
`flow.join`), `quarantine` (явный marker/queue/disposition) и `scenario`
(`scenario_from_trace` с редакцией, written types и `verify`). Все сцены по
умолчанию офлайн, а `model` идёт через провайдера только с `--llm`.

```bash
uv run python -m examples.tour.main                 # все сцены, офлайн
uv run python -m examples.tour.main --scene state   # версии + компакция
uv run python -m examples.tour.main --scene durable --db /tmp/tour.sqlite3
uv run python -m examples.tour.main --scene resilience
uv run python -m examples.tour.main --scene hitl
uv run python -m examples.tour.main --scene keyed_resources
uv run python -m examples.tour.main --scene knowledge
uv run python -m examples.tour.main --scene time_travel
uv run python -m examples.tour.main --scene events
uv run python -m examples.tour.main --scene conflicts
uv run python -m examples.tour.main --scene subflow
uv run python -m examples.tour.main --scene map_reduce
uv run python -m examples.tour.main --scene swarm
uv run python -m examples.tour.main --scene replay
uv run python -m examples.tour.main --scene experiment
uv run python -m examples.tour.main --scene validate
uv run python -m examples.tour.main --scene memory
uv run python -m examples.tour.main --scene catalog
uv run python -m examples.tour.main --scene flow_wiring
uv run python -m examples.tour.main --scene quarantine
uv run python -m examples.tour.main --scene scenario
uv run python -m examples.tour.main --llm --scene model
```

С `--llm` `from_env()` читает `examples/tour/.env` (скопируйте `.env.example`);
без провайдера сцена `model` печатает честный детерминированный бриф. См.
[`examples/tour`](https://github.com/bzdvdn/reactifact/tree/master/examples/tour).

## Тесты

```bash
.venv/bin/python -m pytest      # 1111 тестов (6 пропущены без TEST_PG_DSN)
.venv/bin/mypy                  # строгая типизация по всему репозиторию
.venv/bin/ruff check            # линтер
```

`uv sync` ставит группы dev+web из `pyproject.toml`; `uv build` собирает только
wheel `reactifact` (примеры и docs в пакет не входят).
