# Agent skills

reactifact поставляет **Agent Skills** — файлы `SKILL.md`, которые кодирующие
агенты (Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, …) подгружают
по требованию, чтобы писать код на reactifact так, как задумано. Они лежат
внутри пакета (`reactifact/skills/`), поэтому установленные скиллы всегда
совпадают с версией reactifact.

Для этой библиотеки это важнее, чем для типичной: парадигма reactifact
(артефакты, Flow-ноды/порты/рецепты, эффекты, провенанс) не похожа на
mutation-ориентированные агентные фреймворки, и модель, обученная на них, иначе
напишет императивный код с состоянием, воюющий с рантаймом. Скиллы кодируют
ментальную модель и типовые ошибки — а каждый исполняемый блок кода в
`SKILL.md` прогоняется в CI, поэтому ключевые примеры не гниют незаметно.

**Установленный скилл — канонический API.** Если агент собирается читать
исходники `reactifact` или придумывать helper, сначала нужен скилл: он
версионирован вместе с пакетом и говорит, что существует, что deprecated и
какие формы удалены. Символ, которого нет в скилле, либо внутренний, либо из
другой версии — проверьте `reactifact.__version__`, а не угадывайте.

## Установка

```bash
python -m reactifact skills list                      # что доступно
python -m reactifact skills install                    # -> .agents/skills/
python -m reactifact skills install --target both      # .agents + .claude
python -m reactifact skills install --target opencode  # .opencode/skills/
python -m reactifact skills install --target auto      # существующие skills-директории
python -m reactifact skills install reactifact-agents  # один скилл
python -m reactifact skills show reactifact            # показать SKILL.md
```

`.agents/skills/` — формат, который читают Codex, Cursor, Gemini CLI, Copilot и
OpenCode; Claude Code читает ещё и `.claude/skills/`, а проекты OpenCode могут
использовать `.opencode/skills/`. `--target auto` ставит в уже существующие из
этих директорий (иначе — `.agents/skills/`). Закоммитьте установленную папку,
чтобы вся команда получала одинаковые подсказки.

## Скиллы

| Скилл | Для чего |
| --- | --- |
| `reactifact` | Точка входа: ментальная модель, три инварианта, рабочая петля (design → implement → wire → test → evaluate), инспекция `flow.wiring()`, CI-гейты, таблица маршрутизации и топ-ошибки. Читать первым. |
| `reactifact-agents` | Глубокий авторинг агентов и шагов: `scope=`/`Unscoped`, входы `Select` и пробуждения `Consume`, lifecycle-формы, side-effect-only шаги, все эффекты, id/идемпотентность, провенанс, планирование и когда нужен низкоуровневый API. |
| `reactifact-llm` | LLM-шаги: провайдеры, структурный вывод в типизированные артефакты, `create_tool_agent`/HITL, `@tool`, токен-aware компакция контекста/истории, `ObservationStore`, `ToolPacing`, промпты, бюджеты токенов/стоимости. |
| `reactifact-rag` | Query-time retrieval: источники (filesystem, CSV, JSON, SQLite, web), `add_search_sources`, `add_materialize_doc`, цитаты, `TurnContext` и рецепты (router, plan-execute, reflection, token/count memory). Использует `IndexSource`; для ингестии корпуса — `reactifact-knowledge`. |
| `reactifact-knowledge` | Ингестия и операции: `KnowledgePipeline`, коннекторы (S3/GCS/Azure/GitLab/Confluence/InMemory), экстракторы (PDF/DOCX/XLSX/PPTX/XML), chunking, эмбеддеры, индексы, инкрементальный `DocStore`, полнотекстовый архив, offload, ACL/hybrid retrieval, `run_specs_sync`/ledger/CLI и страница `/knowledge`. |
| `reactifact-testing` | Детерминированные тесты через `ScenarioLab`: ассерты, инъекция сбоев, record/replay, golden-снимки, trace-to-test `TraceScenario` (фильтры/редакция seed'ов/`written_types`), pytest-плагин и CLI `scenario`. |
| `reactifact-eval` | Оценка качества по датасету: многоуровневые метрики, сопоставление типизированных траекторий, LLM-as-judge и CI-гейт. |
| `reactifact-observability` | Трейсы и `TraceStore`/`PostgresStore` (общий `PostgresPool`), live SSE-обновления, multi-run compare/группировка, композиция через `create_observability_router`, адаптеры аттестаций/warehouse, метрики Prometheus, сессии/устойчивость, детерминированный replay и ветвление, CLI graph/trace (`--wiring`, `--dsn`, `--scope`) и wiring-overlay. |
| `reactifact-from-langchain` | Порт кода LangChain/LangGraph: карта понятий и пошаговый рецепт миграции. |
| `reactifact-from-crewai` | Порт CrewAI-команд/flow или сосуществование через MCP: карта понятий, рецепт миграции и запускаемый пример. |

## Если агент игнорирует скиллы

1. Проверьте, что папка есть в проекте, который открыл агент: `skills install`
   без `--target both` пишет только `.agents/skills/`, а сессия Claude Code
   читает `.claude/skills/` (OpenCode — `.opencode/skills/`).
2. Перезапустите сессию после установки: большинство агентов сканируют
   skills-директории при старте.
3. Укажите entry-скилл явно в задаче: «используй скилл `reactifact`».
   Триггером служит `description` во frontmatter — в нём перечислены wiring,
   contracts, `Flow`/порты, CI-гейты и другие симптомы, из-за которых агент
   иначе уходит в исходники.
4. Держите установленную копию в version control: устаревшая копия описывает
   старый API и хуже, чем её отсутствие.

## Структура

Каждый скилл — `reactifact/skills/<name>/SKILL.md` с YAML-frontmatter
(`name`, `description`) и телом-workflow; объёмный справочный материал лежит в
папке `references/` скилла и читается только при необходимости. Блок
```` ```python ```` в `SKILL.md` исполняется в CI, если не начинается с
`# not-run` (иллюстративные фрагменты), поэтому эти примеры остаются
валидными для текущего API.
