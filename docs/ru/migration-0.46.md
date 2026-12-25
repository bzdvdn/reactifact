# Миграция на reactifact 0.46.0

0.46 — широкий релиз по tooling'у и надёжности: parity провайдеров Anthropic и
Gemini (native tools, reasoning, structured output), типизированные события
`ToolLoop`, рецепт `ObservationStore`, trace-to-test сценарии, долгоживущий
MCP-клиент, декларативные политики инструментов, extraction receipts/калибровка,
join-ambiguity guards, поля audit-отчёта hash scope/canonicalization/dirty-version
и более безопасная схема PostgreSQL по умолчанию. Ломающих изменений два;
остальное — additive.

## 1. Таблицы PostgreSQL по умолчанию в схеме `reactifact`

`PostgresStore`, `PostgreSQLKVBackend`, `PostgresDocumentArchive`,
`PostgresJobLedger` и `PgVectorIndex` теперь создают и читают таблицы в схеме
**`reactifact`**, а не в текущей/search_path-схеме соединения (обычно `public`).
Схема создаётся по требованию.

Если данные лежат в `public` (или другой legacy-схеме), выберите один вариант:

- откажитесь от нового поведения для объекта через `schema="public"` (или
  `schema=None` для неквалифицированных таблиц по search_path), либо
- один раз перенесите таблицы и оставьте новый дефолт:

```sql
CREATE SCHEMA IF NOT EXISTS reactifact;
ALTER TABLE public.runs SET SCHEMA reactifact;
ALTER TABLE public.spans SET SCHEMA reactifact;
ALTER TABLE public.tags SET SCHEMA reactifact;
ALTER TABLE public.run_tags SET SCHEMA reactifact;
ALTER TABLE public.hitl_questions SET SCHEMA reactifact;
-- для PostgreSQLKVBackend:
ALTER TABLE public.kv_entries SET SCHEMA reactifact;
ALTER TABLE public.append_entries SET SCHEMA reactifact;
-- knowledge: перенесите в `reactifact` ранее созданные таблицы postgres
-- job ledger / document archive / pgvector.
```

Своё имя namespace должно быть простым идентификатором:

```python
store = PostgresStore(dsn, schema="analytics")
legacy = PostgresStore(dsn, schema="public")
```

Legacy-таблицы в текущей схеме соединения при пустой целевой схеме `reactifact`
больше не выглядят как пустое хранилище молча: инициализация бросает понятный
`RuntimeError` с вариантами переноса/`schema=`. Процессу также нужно право
создавать схему (или схема должна быть создана и выдана заранее).

## 2. `ToolLoop.on_event` получает типизированные события

Hook подкласса изменился с `on_event(name: str, payload: dict)` на
`on_event(event: ToolLoopEvent)`. Классы событий импортируются из
`reactifact.tools`:

```python
# было (<= 0.45)
from reactifact.tools import ToolLoop


class ResearchLoop(ToolLoop):
    async def on_event(self, name: str, payload: dict) -> None:
        if name == "llm_delta":
            print(payload["text"])
        elif name == "tool_result":
            print(payload["tool"], payload["ok"])


# стало (0.46)
from reactifact.tools import TextDelta, ToolResultReady, ToolLoop, ToolLoopEvent


class ResearchLoop(ToolLoop):
    async def on_event(self, event: ToolLoopEvent) -> None:
        if isinstance(event, TextDelta):
            print(event.text)
        elif isinstance(event, ToolResultReady):
            print(event.tool, event.ok)
```

У каждого события есть типизированные поля, `kind`, `to_payload()` (старая
форма словаря) и `to_dict()`. К существующим lifecycle-событиям добавились
`ToolCallsReady`, `ReasoningDelta`, `ObservationsFolded` и `FinalAnswer`. Если
нужна старая форма, `event.kind, event.to_payload()` её воспроизводят.

Deprecated callback-API `recipes.run_tool_loop(on_event=...)` **не изменился** и
по-прежнему получает `(name, payload)`.

Новые удобства:

- per-run слушатель: `await loop.run(context, user=..., on_event=callback)`;
- живой итератор: `async for event in loop.iter_events(context, user=...): ...`;
- `ToolUse(..., on_typed_event=callback)` и
  `create_tool_agent(..., on_typed_event=callback)` добавляют типизированный
  callback рядом с legacy `on_event`.

## 3. Anthropic/Gemini теперь мапят native tools и reasoning

Anthropic и Gemini переводят OpenAI-формат истории инструментов и `tools` в
блоки `tool_use`/`tool_result` и части `functionCall`/`functionResponse`,
включая streaming-дельты вызовов. `parse_tool_calls` читает все три сырых
формата, поэтому `ToolUse(mode="native")` и `ToolLoop` работают с ними;
убирать прежний workaround с JSON-режимом не обязательно.

- Reasoning/thinking больше не смешивается с `LLMResponse.text`: блоки
  `thinking` Anthropic, части `thought` Gemini и
  `reasoning_content`/`reasoning` у OpenAI-совместимых провайдеров попадают в
  `LLMResponse.reasoning` (и `LLMResponseChunk.reasoning` при streaming).
  `RecordingLLM` пишет его в `LLMCall.reasoning`, `MaskingLLM` восстанавливает в
  нём плейсхолдеры, а `ScriptedLLM` принимает `reasoning_content`/`reasoning`.
- Structured output (`response_format` из `structured_llm` /
  `json_schema_llm`) мапится нативно: Anthropic добавляет вынужденный
  schema-инструмент `tool_use` и парсит его input JSON; Gemini ставит
  `response_mime_type: application/json` и `responseSchema`;
  OpenAI-совместимые провайдеры пробрасывают `response_format` как раньше.
- Usage и `finish_reason`/`stop_reason` сохраняются единообразно, включая
  терминальные streaming-чанки.

Свои реализации `LLMProvider` не затронуты: `LLMResponse.reasoning` и
`LLMResponseChunk.reasoning` по умолчанию равны `""`.

## 4. Новый additive tooling

- **`ToolPolicy`** — `reactifact.tools` экспортирует `ToolPolicy`,
  `DefaultToolPolicy`, `ToolPolicyDecision`, `evaluate_tool_policy` и
  `policy_guard`. Передайте `ToolLoop(tool_policy=DefaultToolPolicy())` (или
  `run_tool_loop(tool_policy=...)`), чтобы декларативно вычислять
  allow/deny/approve до `guard_tool`; решения пишутся как trace-decision
  `tool_policy`. В blocking-цикле отказ/требование одобрения становится
  `TOOL_BLOCKED`-наблюдением с причиной `FORBIDDEN:` или
  `APPROVAL_REQUIRED:`. Если destructive-инструменты уже гейтятся через HITL,
  передайте `DefaultToolPolicy(allow_destructive=True)` или оставьте
  `tool_policy=None`.
- **Рецепт `ObservationStore`** — `reactifact.recipes` экспортирует
  `ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`
  и `make_observation_read_tool`; подключайте через `compact_history`, чтобы
  держать полные выводы инструментов вне промпта с постраничным чтением
  `obs://`.
- **Trace-to-test** — `reactifact.testing` экспортирует `TraceScenario` и
  `scenario_from_trace`; `ScenarioLab.from_trace(app, trace)` привязывает lab, а
  `reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json`
  экспортирует сценарий (`--dsn` для `PostgresStore`). Seeds выводятся из
  внешних чтений trace; передайте `seed=` явно, если payload в trace усечён.
- **Artifact expectations** — `reactifact` экспортирует `Expectation`,
  `ExpectationOp`, `ExpectationAction`, `ExpectationManifest`,
  `ExpectationResult` и `ExpectationViolation`. Привязка:
  `flow.node(..., expectations=[...], on_expectation_violation=ExpectationAction.BLOCK)`;
  проверка идёт до commit (`BLOCK` бросает, `FLAG` пишет result-артефакт), хеш
  манифеста кладётся в Context и виден в `AuditReport`. `ApprovalState` теперь
  общий lifecycle-enum, экспортируемый из `reactifact.recipes`.
- **MCP lifecycle** — `reactifact.mcp` экспортирует `MCPClient`,
  `mcp_stdio_client` и `mcp_http_client`: кэшируемые/обновляемые инструменты,
  namespace через `prefix=` (`MCPTool.call_name` хранит удалённое имя),
  `refresh_tools()`, `attach(session)` после переподключения, а также
  `list_resources`/`list_resource_templates`/`read_resource`/
  `list_prompts`/`get_prompt`. Старые хелперы `*_tools` работают как раньше и
  принимают `prefix=`.
- **Трассировка MCP-сервера и несколько trace-дашбордов** — `reactifact.mcp`
  экспортирует `MCPTraceConfig`, `MCPTraceContext`, `MCPRequestInfo`,
  `McpToolCall` и `mcp_columns`; передайте `tracing=` в `create_mcp_server`,
  чтобы записывать один самостоятельный `RunTrace` на `tools/call` с
  артефактом `McpToolCall` и `ToolRun` (scope/session/metadata на каждый вызов,
  опциональный аргумент колбэка `MCPRequestInfo` с request id/transport/
  protocol/clientInfo, аргументы opt-in, редакция/лимиты, опциональный
  `classify_error`). Несколько `create_trace_router` могут делить один store с
  разными `prefix`/`scope`/`columns`; `dashboard_id=` разделяет браузерные
  настройки колонок и views.

## 5. Что остаётся

- Фасада `Agent` по-прежнему нет: используйте `Flow` / `create_tool_agent` /
  `ToolLoop` / `ToolUse`.
- `run_tool_loop(...)` остаётся deprecated-обёрткой совместимости со старым
  callback-контрактом.
- Durable execution и распределённый runner отложены до следующего релиза.

## 6. Support-пример: approval hash-теги и legacy pending-вопросы

`PendingQuestion` в примере теперь хранит `decision_hash_algorithm` и
`decision_hash_canonicalization` вместе с привязкой к decision. Старые
pre-0.46 привязки без тегов проверяются замороженным
`reactifact.legacy.canonical_json_v1` и дают `ApprovalState.LEGACY`; отсутствие
binding/hash-метаданных или неподдерживаемый verifier даёт `UNVERIFIABLE` —
такие строки нужно дренировать или переспросить (никогда не auto-approve).
`Reply.approval_hash_canonicalization` записывает тег canonicalizer’а, которым
проверен hash.

Rolling deploy: теги пишутся в том же состоянии/коммите, что и decision/pending
question; legacy-read включайте только после остановки старых воркеров или
когда все писатели уже ставят теги. Иначе старый воркер может записать
untagged-hash, пока новый код читает; такие строки нужно отправлять на
re-ask/reconciliation, а не применять молча.
