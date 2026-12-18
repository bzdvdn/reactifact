> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Миграция на reactifact 0.38.0

0.38 добавляет первоклассный progress-kind `tool` и небольшие SSE-хелперы.
В чат-протоколе появился **четвёртый кадр** (`tool`), объявления инструментов
переехали с внутреннего `agent`, а `create_chat_router` теперь по умолчанию
включает keep-alive комментарии и кадр ошибки. Если вы вызываете только
`Chat.invoke` / `Chat.answer` / `Chat.history`, менять ничего не нужно;
транспортам и самописным клиентам стоит пройти чек-лист.

`CHANGELOG.md` — полный список; эта страница — чек-лист миграции.

## Коротко

| Если вы… | Сделайте |
| --- | --- |
| сами парсите SSE-кадры | обрабатывайте или игнорируйте `event: tool`; не отправляйте неизвестные события в `message` |
| форвардили `agent`, чтобы видеть вызовы инструментов | добавьте `"tool"` в `status_kinds` (или уберите override) |
| сериализуете `ChatEvent` | используйте `model_dump(mode="json")` / `str(kind)` для строкового kind |
| генерируете клиентов из OpenAPI | перегенерируйте: `ChatEvent.kind` теперь ссылается на `ChatEventKind` |
| используете самописный SSE-парсер | пропускайте строки, начинающиеся с `:` (keep-alive) |
| хотите старый провод байт-в-байт | см. раздел «Оставить старый провод» ниже |

## Четвёртый кадр: `tool`

Вызов инструмента теперь — два собственных кадра вместо общего статуса:

```text
event: session
data: {"session_id": "s1"}

event: status
data: {"message": "Найдено 3 совпадения", "data": {"source": "docs"}, "source_kind": "status"}

event: tool
data: {"message": "Calling tool 'kubectl_get'…", "data": {"tool": "kubectl_get", "phase": "start"}, "source_kind": "tool"}

event: tool
data: {"message": "Tool 'kubectl_get' finished", "data": {"tool": "kubectl_get", "phase": "end", "ok": true, "latency_ms": 12.4}, "source_kind": "tool"}

event: message
data: {"reply": "…", "waiting": false}
```

Kinds кадров: `session`, `status`, `tool`, `message` (`ChatEventKind`).
`ChatEvent.data` несёт исходный `ProgressEvent.data`, а
`ChatEvent.source_kind` — kind производителя (`status`, `agent`, `tool` или
собственный kind приложения). `Chat` по умолчанию форвардит
`("status", "tool")`, поэтому `tool`-кадры появляются без настройки.

**Главное правило:** не отправляйте неизвестные kinds в терминальный ответ.
Клиент, который заканчивается `else { showReply(payload) }`, покажет вызов
инструмента как пустой ответ. Обработайте `tool` явно или игнорируйте
незнакомые кадры:

```js
if (event === "session") { … }
else if (event === "status" || event === "tool") { showProgress(payload.message); }
else if (event === "message") { showReply(payload.reply); }
// остальное: игнорировать
```

Если нужны только прежние три кадра:

```python
chat = app.chat(..., status_kinds=("status",))
# или отфильтровать на транспорте:
router = create_chat_router(chat, forward_kinds=("session", "status", "message"))
```

## Объявления инструментов: `agent` → `tool`

`ToolUse`, `ToolUseHITL` и `run_tool_loop` раньше публиковали вызовы с
`kind="agent"` (внутренняя категория). Теперь это `kind="tool"`, поэтому
приложению, которое включало `agent` ради «Calling tool…», нужно добавить
`"tool"`:

```python
# было
chat = app.chat(..., status_kinds=("status", "agent"))

# стало — `agent` по-прежнему показывает внутренние статусы, `tool` — вызовы
chat = app.chat(..., status_kinds=("status", "agent", "tool"))
```

`status_filter(event)`, который проверял `event.kind == "agent"` ради
инструментов, теперь видит `event.kind == "tool"`; для одного конкретного
инструмента фильтруйте по `event.data["tool"]`.

## `ChatEventKind` — строковый enum

`ChatEvent.kind` — это `ChatEventKind` (`StrEnum`), а не `Literal`. Сравнения
во время выполнения не изменились: `event.kind == "status"` и
`event.kind == ChatEventKind.STATUS` работают, JSON отдаёт ту же строку.

Два отличия:

- `ChatEvent(...).model_dump()["kind"]` — член enum. Для строки используйте
  `model_dump(mode="json")` или `str(event.kind)`.
- JSON Schema (и OpenAPI чат-роутера) теперь ссылается на
  `$defs/ChatEventKind` вместо inline-enum. Перегенерируйте клиентов; значения
  те же плюс `tool`.

У `ChatEvent` появились `data` и `source_kind` (по умолчанию пустые), поэтому
строгие сериализаторы самой модели увидят два новых ключа. Payload роутера тоже
аддитивен: у progress-кадра остаётся `message`, могут добавиться `data` и
`source_kind`.

## SSE-дефолты `create_chat_router`

Роутер теперь построен на `reactifact.web.create_sse_response`:

- **`heartbeat=15.0`** — после 15 секунд тишины в поток уходит комментарий
  `: ping`. SSE-клиенты игнорируют комментарии по спецификации; самописный
  парсер должен пропускать строки, начинающиеся с `:`, и не делать
  `JSON.parse` для кадра без строки `data:`. Отключается `heartbeat=None`.
- **`error_event="error"`** — падение продюсера превращается в один кадр
  `{"code": "RuntimeError", "message": "…"}` вместо оборванного ответа.
  Обрабатывайте его или отключите `error_event=None`.
- `done_event` по-прежнему выключен; передайте `done_event="done"` для
  терминального маркера.

Хелперы публичные, если пишете свой роут: `SSEEvent`,
`sse(..., id=, retry=)`, `sse_stream(events, heartbeat=...)` и
`create_sse_response(events, ...)`. Вызов `sse(event, data)` без новых
keyword-аргументов даёт ровно те же байты, что и раньше.

## `reactifact.chat` — пакет

Модуль на 1.6k строк разбит на `events`, `reply`, `turn`, `memory`, `engine`
и `facade`. Поверхность импорта не изменилась:

```python
from reactifact.chat import Chat, ChatEvent, ChatEventKind, ChatMemory, ChatReply
```

`ChatEvent.__module__` и остальные теперь указывают на подмодуль. Pickle,
записанные в 0.37 (они ссылаются на `reactifact.chat.ChatEvent`), по-прежнему
загружаются, потому что пакет реэкспортирует имена; pickle из 0.38 ссылаются
на `reactifact.chat.events` и требуют 0.38+. Менять ничего не нужно, если вы не
пинните пути модулей в документации или тулинге.

## Мелочи

- `sse()` принимает keyword-only `id` и `retry`; старые вызовы не меняются.
- Дедупликация прогресса сравнивает `(kind, message, data)`, а не только
  сообщение: два объявления с одинаковым текстом и разными `data` теперь
  доходят оба.
- Подтверждённый destructive-инструмент (`ToolUseHITL` resume) теперь тоже
  шлёт `tool`-кадры start/end.
- `ProgressEvent.kind` типизирован как `ProgressKind | str`; собственные строки
  работают, `to_dict()` по-прежнему отдаёт строку.

## Оставить старый провод

Если клиент пока нельзя обновить, верните контракт 0.37 целиком:

```python
chat = app.chat(..., status_kinds=("status",))

router = create_chat_router(
    chat,
    forward_kinds=("session", "status", "message"),
    heartbeat=None,
    error_event=None,
)
```

Это убирает `tool`-кадры, keep-alive комментарии и кадр ошибки.
`payload_shaper` может убрать `data`/`source_kind`, если строгому потребителю
нужен ровно прежний payload `{"message": ...}`.

## Чек-лист

- [ ] Самописные SSE-клиенты обрабатывают `tool` или игнорируют неизвестные кадры.
- [ ] `status_kinds`, которые полагались на `agent` для инструментов, включают `"tool"`.
- [ ] Потребители `model_dump()` используют `mode="json"` / `str(kind)`.
- [ ] Сгенерированные OpenAPI-клиенты перегенерированы.
- [ ] Самописные SSE-парсеры пропускают keep-alive строки `:`.
- [ ] Кадр ошибки (`event: error`) обрабатывается или `error_event=None`.
- [ ] `from reactifact.chat import …` работает (действий не требуется).
