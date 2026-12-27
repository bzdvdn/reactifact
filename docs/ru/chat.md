# Многоходовой чат

Диалог — состояние, которое сохраняется между ходами: приложение вводит
сообщение, ноды реагируют, ответ читается обратно, а `Context` хранится под
`session_id`, чтобы следующий ход — и следующий процесс — его видел.

## Flow или Application

Скомпилируйте `Flow` и откройте чат через app:

```python
# not-run: illustrative — у flow вход ConversationMessage и выход ответа
from reactifact import RunConfig

app = flow.compile(config=RunConfig(traces=True))
chat = app.chat(store="sessions.db")
```

`app.chat()` разделяет tracer, trace store и `override()` fakes приложения;
явный `config=` заменяет конфиг приложения целиком. `Chat(..., trace_store=...)`
заимствует store, которым владеете вы, и не закрывает его. Для сырого
Flow/Application `Chat` валидирует контракт по умолчанию (`validate=False` —
escape hatch; `resource_types=` покрывает типизированные ресурсы из callable
`RunConfig.resources`). `Chat.describe(with_memory=True)` включает memory-агентов
чата; `with_memory=False` — только пользовательский граф.

## Если вы знаете LangGraph

| LangGraph | reactifact |
| --- | --- |
| `thread_id` + checkpointer | `session_id` + `SessionStore` (`FileKVBackend` / `SQLiteKVBackend` / `PostgreSQLKVBackend`) |
| `MessagesState` + reducer | `Conversation` / `ConversationMessage`; состояние — типизированные артефакты с версиями |
| `graph.invoke(input, config)` | `Chat.stream()/invoke()` |
| `interrupt()` / `Command(resume=…)` | `Human[T]` → `PendingQuestion` → `ctx.resume(...)` (типизированно); `PendingQuestion` + `add_approval_interpreter` для free-text хода Chat |
| история/checkpoint | `context.history()` / `context.checkout(v)` / `context.branch()` / `reactifact replay` |
| ограничить/суммаризировать транскрипт | `ChatMemory` → `add_window_pruner` / `add_rolling_digest_summarizer`; `Context.compact` — для истории |
| `store` (между тредами) | `MemoryStore` (namespace, TTL, `forget_source`); `SessionStore` остаётся историей |

## Канонический чат

`Chat` владеет сессиями, циклом хода и историей; `create_chat_router` монтирует
его как SSE в FastAPI. Настройте его скомпилированным Flow и chat-хуками:

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources
from reactifact.recipes.conversation import (
    ConversationMessage, conversation_state, create_turn,
)
from reactifact.session import SessionStore
from reactifact.checkpoints import SQLiteKVBackend


class Answer(BaseModel):
    text: str


async def answer(message: ConversationMessage) -> Answer:
    return Answer(text=f"echo: {message.text}")


flow = Flow("chat")
message = flow.input(ConversationMessage)
out = flow.node(answer, inputs={"message": message}, name="answer")
flow.output(out)

assistant = flow.compile(
    config=RunConfig(resources=RuntimeResources(llm=my_llm))
).chat(
    store=SessionStore(SQLiteKVBackend("./sessions.db")),
    create_message=create_turn,
    reply=lambda ctx, msg_id: {"reply": latest_answer_text(ctx)},
    session_state=conversation_state,
)

await assistant.invoke("what's the refund policy?", session_id="user-1")
await assistant.history(session_id="user-1")
```

`app.chat(store=...)` — прямая форма той же проводки.

Фасад повторяет `Application`: `app.chat(config=RunConfig(traces=True|path))`
открывает `TraceStore`, `trace_sample=...` применяет sampling,
`trace_background=True` экспортирует трейсы вне критического пути хода (очередь
сбрасывается в `chat.aclose()` / lifespan приложения),
`RunConfig(lifespan=...)` + `async with chat:` владеет долгоживущими ресурсами,
`await chat.answer(...)` возвращает типизированный `answer_type`.

`status_kinds` выбирает, какие kinds прогресса становятся кадрами; по умолчанию
`("status", "tool")`. Событие `tool` становится кадром `tool`, остальное — `status`.
`status_filter(event)` может фильтровать по `event.data` до отправки.

```python
# not-run: illustrative
async for frame in assistant.stream("hi", session_id="s1"):
    if frame.kind == "tool":
        show_tool_step(frame.message, frame.data)
    elif frame.kind == "status":
        show_status(frame.message, frame.data)
```

Кадры tool lifecycle приходят из `create_tool_agent`, `ToolLoop` и
`@tool(progress=...)` (`phase="start"/"end"`, `tool`, `ok`, `latency_ms`).
`ChatEvent.data` хранит исходный `ProgressEvent.data`, `source_kind` — kind
producer'а.

**SSE.** `reactifact.web` экспортирует `sse`, `SSEEvent`, `sse_stream` и
`create_sse_response`:

```python
# not-run: illustrative — assistant выше
from reactifact.web import SSEEvent, create_sse_response

async def frames():
    async for frame in assistant.stream(text, session_id=sid):
        yield SSEEvent(frame.kind, {"message": frame.message, "data": frame.data})

return create_sse_response(frames(), done_event="done", heartbeat=15)
```

`create_sse_response` добавляет no-cache/no-buffering заголовки, шлёт `: ping`
во время простоя, превращает падение producer'а в один `error` кадр и не считает
disconnect клиента ошибкой.

`RunConfig.lifespan` и `RunConfig.resources` не слоятся: `lifespan` — один
app-wide `RuntimeResources` и `async with app`; per-turn `resources` factory — для
свежих клиентов. Process-level сервисы захватывайте в closure фабрики и
закрывайте в lifespan транспорта.

**Per-request metadata в `create_message`.** Хук может принимать `(ctx, text)`,
`(ctx, text, session_id)` или `(ctx, text, session_id, request)` (по arity). Во
время него `ctx.request` — тот же mapping, что передан в `stream(..., request=...)`.

```python
# not-run: illustrative
def create_message(ctx, text, session_id):
    return ctx.create(UserQuery(
        text=text,
        session_id=session_id,
        category=ctx.request.get("category", ""),
    )).id

await assistant.invoke("...", session_id="s1", request={"category": "helm"})
```

**Per-request resources:**

```python
config = RunConfig(
    resources=lambda ctx: build_resources(ctx.request.get("user")),
)
```

**Внешние side effects.** Если нода возвращает `Outbox(...)`, передайте
`dispatcher=` (и опционально `on_dispatch_error=`) в `app.chat(...)`; после
каждого commit'а действия доставляются один раз:

```python
# not-run: illustrative
async def dispatch(context, action):
    await send_notification(action.data.payload)

app.chat(..., dispatcher=dispatch)
```

Без него `PendingAction` остаётся `pending`, пока что-то его не вычитает — см.
[Durability → Outbox](durability.md).

## Рецепт разговора

`ConversationMessage` — канонический артефакт `role`/`text`/`turn`/`session_id`.
`Conversation` обобщён над **вашей** моделью сообщения (любой моделью с
`role`/`text`):

```python
# not-run: illustrative
from reactifact.recipes.conversation import Conversation, ConversationMessage

conv = Conversation()
conv = Conversation(MyMessage)

conv.create_turn(ctx, "refund policy?", session_id="s1")
history = conv.transcript(ctx, window=20)
```

`transcript` рендерит от старых к новым (`window` — последние N, `0` — пусто);
`conversation_state` — payload `session_state=`. Для раздельных моделей сторон
(`Question` + `FinalResponse`, `UserMsg` + `ChatReply`) используйте `Transcript` +
`MessageSpec`:

```python
from reactifact.recipes.conversation import MessageSpec, Transcript

view = Transcript([
    MessageSpec(Question, "user"),
    MessageSpec(FinalResponse, "assistant", render=render_answer),
])
history = view.messages(ctx, window=20)
```

`view.entries(ctx)` возвращает упорядоченные пары `TranscriptEntry(spec, artifact)`.
`view.history(ctx, before_id=..., limit=...)` отдаёт упорядоченный срез до
указанного артефакта (с необязательным ограничением на хвост), чтобы
rewrite/summarize-ноды не сканировали `list_artifacts()` вручную; неизвестный
`before_id` бросает `KeyError`.

## Ограниченная память

`ChatMemory` в `Chat` подключает memory-рецепты:

```python
# not-run: illustrative
from reactifact.chat import ChatMemory
from reactifact.recipes.conversation import ConversationMessage

assistant = flow.compile().chat(
    memory=ChatMemory(
        message_type=ConversationMessage,
        keep=20,                 # последние 20 сырых сообщений (add_window_pruner)
        # или сжатие вместо удаления:
        # summarize=my_summarize,
        # summary_type=Summary,
        # build_summary=lambda t: Summary(text=t),
        compact_commits=200,
    ),
)
```

Используйте одну форму памяти или другую, не обе: pruning хранит сырое окно;
summarizing сворачивает устаревшие сообщения в растущий digest и удаляет их.
`compact_commits` ортогонален и не требует `message_type`, поэтому
`ChatMemory(compact_commits=…)` — самостоятельная политика.

Для разнородных тредов передайте `message_types=[UserQuery, Answer]` или
marker-базу (`ChatMessage`), от которой наследуются конкретные типы; ноды памяти
просыпаются на каждый перечисленный тип (и подклассы для marker-базы).

## Три вида памяти

| Что | Где живёт | Время жизни | Для чего |
| --- | --- | --- | --- |
| История диалога | `SessionStore` + session `Context` | по `session_id` | продолжить/replay тред |
| Рабочее окно | `ChatMemory`, `Context.compact` | живой `Context` | ограничить промпт/историю |
| Долгосрочные факты | `MemoryStore` | namespace, TTL/`forget_source` | предпочтения между сессиями |
| Трейсы эксплуатации | `TraceStore` | retention policy | отладка/мониторинг качества |

## HITL-ходы

Ход может остановиться для человека без спец-машинерии: вопрос — артефакт, ответ —
патч:

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Human


class Approval(BaseModel):
    approved: bool


def ask(report: Report) -> Human[Approval]:
    return Human("Approve this estimate?", kind="approval")


# позже из вашего API/handler:
ctx.resume(question_id, {"approved": True})
```

Типизированные ответы валидируются на границе и возобновляются через
`Chat.respond`:

```python
# not-run: illustrative
payload = await assistant.invoke("ship it", session_id="s1")
# payload["waiting"] is True; payload["question"]["schema"] — JSON Schema

answer = await assistant.respond(
    "s1",
    payload["question"]["id"],
    {"approved": True},
)
# невалидный ответ -> AnswerValidationError; неизвестный вопрос -> LookupError;
# уже отвеченный -> ChatConfigError; ни одна из ошибок не меняет сессию.
```

`respond_stream(...)` — потоковый вариант (и `Chat.test_client()` пробрасывает
оба). По HTTP `create_chat_router` / `Chat.http()` дают
`POST /api/chat/answer` с
`{"session_id": "...", "question_id": "...", "answer": {...}}` (`ChatRoutes.answer`
меняет путь или отключает маршрут): ошибка валидации — `422` с
`{"detail": {"errors": [...]}}`, неизвестный вопрос — `404`, уже отвеченный —
`409`. Вопрос без схемы — free-text (ответ-строка); вопрос `Human[T]` ожидает
объект, проверенный по JSON Schema `T` до `Context.resume`.
`validate_answer(schema, answer)` — dependency-free хелпер для обоих путей.
Одобрения в tool-loop тоже могут нести схему: передайте
`approval_schema=Model` в `create_tool_agent(..., hitl=True)` (типизированный
ответ должен содержать булево поле `approved`).

Ожидающий вопрос — состояние, поэтому переживает перезапуск. См. примеры
`devops` и `repair`.

## Rewind и resume

- **Продолжить** прерванный запуск: открыть сессию и `arun()` — pending-триггеры
  восстановлены.
- **Rewind**: `context.checkout(version)` (запрещено ниже compaction baseline) или
  `context.branch()` для альтернативы без изменения оригинала.
- **Инспекция**: `context.diff(v1, v2)` показывает изменения; `reactifact replay`
  восстанавливает причину.

## Связанное

- [Durability & resume](durability.md)
- [Рецепты](recipes.md)
- [`examples/chat`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat)
- [Quickstart §3](quickstart.md)
