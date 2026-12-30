# Матрица портов — канонические паттерны агентов на reactifact

Какие классические примеры LangGraph / LangChain / CrewAI / AutoGen / Haystack
/ DSPy мы выражаем и как. Каждая строка сопоставляет каноническую идею с нашим
идиомом и конкретным примером (`examples/`).

| Каноническая идея | Где показана | Наш идиом | Пример |
| --- | --- | --- | --- |
| Цикл инструментов (ReAct) | LangGraph, LangChain | `create_tool_agent` (blocking/HITL) + `@tool`, `FunctionTool` | `devops` |
| HITL-одобрение инструмента | LangGraph, CrewAI | `Ask` → `Resume` (§60); `create_tool_agent(hitl=True, tool_policy=...)` | `devops`, `repo_agent` |
| Time-travel / ветвление по чекпойнтам | LangGraph | `Context.branch()`, параллельные рантаймы, трёхсторонний `merge()` | `forklab` |
| RAG (retrieve→augment→generate) | LangChain, Haystack, LlamaIndex | sources + `add_search_sources` + `add_materialize_doc` + evidence→claims | `knowledge` |
| Структурный вывод / extraction / роутер | LangChain | `StructuredLLM` / `PromptTemplate` / `llm_reply` | везде |
| Стадийный пайплайн с перепланированием (state machine на `stage`; план строится одним LLM-вызовом целиком, не пошаговым циклом ниже — это не `PlanExecute`) | LangGraph | produce, гейтящиеся на `Project.stage` + `changed_fields`/`earliest_stage`/`downstream_fields` (изменить→пересобрать) | `repair` |
| Eval-driven разработка (DSPy) | DSPy | многоуровневые метрики `reactifact.eval` (§56) | `examples` + тесты |
| Бюджет инструментов / честность сбоя | — | `Budget` + детерминированные фолбэки, пути `None` (§59) | `devops`, `repair` |
| Внешние side effects (outbox) | — | `Act` + `Runtime(dispatcher=...)`, stable id, replay-safe state; optional `LedgerOutboxDispatcher` + `EffectLedger` | `outbox`, `support` |
| Очередь и retention quarantine | — | `QUARANTINE` marker + owner, `quarantine_queue` / `/hitl?tab=quarantine`, `record_quarantine_disposition`, `prune_quarantine` | `support` |
| Внешние эффекты по бизнес-ключу | — | `EffectLedger` / `PostgresEffectLedger` + `LedgerOutboxDispatcher` | `support`, `outbox` |
| Code review / diff analysis | — | детерминированные rule-шаги + опциональные `StructuredLLM` findings, связанный отчёт | `code_review` |
| Примитивы фреймворка (версии, селекторы, durability) | — | `version_history`/`diff`/`compact`, `Latest`/`debounce`, `SessionStore`/replay | `tour` |

Всё выше работает **офлайн** (детерминированные фолбэки) и, с моделью через
`.env`, использует настоящий LLM — см. `docs/ru/effects.md` о ментальной модели
и `docs/ru/recipes.md` о строительных блоках.
