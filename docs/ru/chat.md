# Multi-turn и чат

Разговор — это просто состояние, живущее между ходами: приложение вносит
сообщение пользователя, агенты реагируют, ответ читается обратно, а весь
`Context` хранится под `session_id`, так что следующий ход — и следующий
процесс — его видит. Эта страница сводит воедино элементы multi-turn (и их
аналоги в LangGraph).

## Pipeline или приложение

Открывайте чат из скомпилированного приложения; `Chat(pipeline=...)` принимает и `Pipeline`, и `Application` напрямую:

```python
from reactifact import Application
app = PIPELINE.to_application(config=RunConfig(traces=True))

chat = app.chat(store="sessions.db")   # app.pipeline + app.config + app.validation
```

`app.chat()` также использует tracer, trace store и `override()`-подмены
приложения; явный `config=` заменяет конфиг приложения целиком (и владеет своим
store). `Chat(..., trace_store=...)` заимствует уже существующий store и не
закрывает его. Для сырого `Pipeline` `Chat`
по умолчанию валидирует контракт (`validate=False` — escape hatch;
`resource_types=` покрывает типизированные ресурсы из фабрики `RunConfig.resources`).
`Chat.describe(with_memory=True)` включает memory agents чата;
`with_memory=False` — только pipeline/user проводку.

## Если вы знаете LangGraph

| LangGraph | reactifact |
| --- | --- |
| `thread_id` + checkpointer | `session_id` + `SessionStore` (`FileKVBackend` / `SQLiteKVBackend` / `PostgreSQLKVBackend`) |
| `MessagesState` + reducer `add_messages` | `Conversation` / `ConversationMessage` (`recipes.conversation`); состояние — типизированные артефакты, версионируемые на каждое изменение |
| `graph.invoke(input, config)` | `Chat.stream()/invoke()` или `run_message()` для своего цикла |
| `interrupt()` / `Command(resume=…)` | `Ask(...)` → `PendingQuestion` → `Resume(...)` |
| `get_state_history` / resume с checkpoint | `context.history()` / `context.checkout(v)` / `context.branch()` / `reactifact replay` |
| ограничить транскрипт / суммаризовать | `ChatMemory` → `WindowPruner` / `RollingDigestSummarizer`; `Context.compact` для истории |
| `store` (долговременная память между потоками) | рецепт `MemoryStore` (namespaced-факты, TTL, `forget_source`); `SessionStore` остаётся историей разговора — см. [Рецепты](recipes.md#memorystore-namespaced-long-term-memory-27) |

Отличие в сути: reducer сливает непрозрачные сообщения, а reactifact хранит
**типизированные версионируемые артефакты** — поэтому провенанс хода,
возможность `diff` двух ходов и откат суть свойства самого состояния.

## Канонический чат

`Chat` владеет сессиями, циклом хода и историей; `create_chat_router`
монтирует его как SSE на вашем FastAPI-приложении. Настройка через `Pipeline` и хуки:

```python
from reactifact import RuntimeResources, Application
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.recipes.conversation import (
    ConversationMessage, conversation_state, create_turn,
)
from reactifact.session import SessionStore

pipeline = Pipeline(seed_type=ConversationMessage)
pipeline.on(ConversationMessage, ANSWER, name="answer")

from reactifact import RunConfig

assistant = Application(
    pipeline,
    config=RunConfig(resources=lambda _ctx: RuntimeResources(llm=my_llm)),
).chat(
    store=SessionStore(SQLiteKVBackend("./sessions.db")),
    create_message=create_turn,          # записать сообщение пользователя как ConversationMessage
    reply=my_reply,                      # (ctx, msg_id) -> {"reply": ...}
    session_state=conversation_state,    # как history() восстанавливает поток
)

await assistant.invoke("what's the refund policy?", session_id="user-1")
await assistant.history(session_id="user-1")   # поток на данный момент
```

`app.chat(store=…)` — прямая форма той же проводки; legacy-фасад
`quick.chat_agent(pipeline, store=…)` оставлен только для совместимости.

Фасад повторяет `Application` там, где это важно:
`app.chat(config=RunConfig(traces=True|path))` открывает `TraceStore`,
`RunConfig(trace_sample=...)` применяет ту же политику сэмплинга,
`RunConfig(lifespan=...)` + `async with chat:` владеет долгоживущими ресурсами, а
`await chat.answer(...)` возвращает типизированный `answer_type`, а не
транспортный payload.

`status_kinds` выбирает, какие kinds progress-событий становятся кадрами. По
умолчанию `("status", "tool")`: progress-событие `tool` становится `tool`-кадром,
остальные — `status`-кадром. `status_filter(event)` дополнительно фильтрует по
`event.data` (например, по имени одного инструмента) до отправки кадра.

```python
async for frame in assistant.stream("hi", session_id="s1"):
    if frame.kind == "tool":
        show_tool_step(frame.message, frame.data)  # {"tool", "phase", "ok", …}
    elif frame.kind == "status":
        show_status(frame.message, frame.data)     # {"source", "count", …}
```

`tool`-кадры порождают `ToolUse`, `ToolUseHITL` и `run_tool_loop`
(`phase="start"`/`"end"`, `tool`, `ok`, `latency_ms`), поэтому UI рисует шаг на
вызов без разбора строк. `ChatEvent.data` несёт исходный `ProgressEvent.data`, а
`ChatEvent.source_kind` сохраняет kind производителя (`status`, `agent`, `tool`
или собственный kind приложения). Обновляете клиент с 0.37? Смотрите
[гайд миграции 0.38](migration-0.38.md) — кадры, SSE-дефолты и отключалки.

**SSE-хелперы.** `reactifact.web` экспортирует `sse(event, data, id=, retry=)`,
`SSEEvent`, `sse_stream(events, heartbeat=15)` и
`create_sse_response(events, …)`:

```python
from reactifact.web import SSEEvent, create_sse_response

async def frames():
    async for frame in assistant.stream(text, session_id=sid):
        yield SSEEvent(frame.kind, {"message": frame.message, "data": frame.data})

return create_sse_response(frames(), done_event="done", heartbeat=15)
```

`create_sse_response` добавляет `Cache-Control: no-cache` и
`X-Accel-Buffering: no`, шлёт комментарии `: ping`, пока продюсер молчит (не
отменяя его), превращает падение продюсера в один `error`-кадр
(`code`/`message`) и не считает отключение клиента ошибкой.

`RunConfig.lifespan` и `RunConfig.resources` не слоистые. Используйте
`lifespan` для одного app-wide `RuntimeResources` и входите в `async with app`;
per-turn `resources` factory — для свежих клиентов. Если процесс-сервис должен
жить дольше хода, а клиенты —per-turn, закрывайте сервис в lifespan транспорта
и передавайте его в замыкание фабрики; не добавляйте ad-hoc атрибуты в `Chat`:

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    knowledge = KnowledgeResources()
    app.state.chat = build_assistant(knowledge_resources=knowledge)
    try:
        yield
    finally:
        await knowledge.aclose()
```

`build_assistant` может захватить `knowledge` в `RunConfig.resources` factory;
эта фабрика по-прежнему владеет и закрывает каждый per-turn ресурс.

**Per-request метаданные в `create_message`.** Хук может принимать
`(ctx, text)`, `(ctx, text, session_id)` или `(ctx, text, session_id,
request)` (определяется по арности). Во время его вызова `ctx.request` — тот
же mapping, что передан в `stream(..., request=...)`, поэтому категорию/
тенанта/пользователя хода можно записать в артефакт пользователя без
собственного `ContextVar`:

```python
def create_message(ctx, text, session_id):
    return ctx.create(UserQuery(
        text=text,
        session_id=session_id,
        category=ctx.request.get("category", ""),
    )).id

await assistant.invoke("...", session_id="s1", request={"category": "helm"})
```

`RunConfig.resources` может быть и обычным экземпляром `RuntimeResources`, если
нужен один долгоживущий провайдер на все сессии. Callable
`RunConfig.resources` владеет провайдером: кладите его в возвращаемый
`RuntimeResources`. App-wide провайдер задаётся один раз в
`RunConfig(resources=RuntimeResources(llm=...))`; per-turn фабрика — это scope,
который его переопределяет. Per-turn budget/deadline/токены и
обёртки трейсинга ставятся на поверхностную копию, поэтому конкурентные ходы
не мутируют общий экземпляр.

**Per-request ресурсы.** Фабрика `RunConfig.resources` получает
`ResourceContext` (`session_id` и типизированный `request`) и собирает ресурсы,
скоупированные на пользователя/тенанта, вместо одного изменяемого экземпляра:

```python
config = RunConfig(
    resources=lambda ctx: build_resources(ctx.request.get("user")),
)
app = pipeline.to_application(config=config)
```

`ctx.request` — типизированный `CurrentRequest`; лишние ключи не добавляются.
Если ходу нужен id сессии, прочитайте `ctx.session_id` или id из request,
собранного `request_factory`.
`history()` — read-only и не вызывает фабрику; общий экземпляр
`RuntimeResources` по-прежнему прикрепляется для кастомного `session_state`.

**Внешние side effects.** Если агент в чате записывает намерение через
`Act(...)`, передайте `dispatcher=` (и, при желании,
`on_dispatch_error=`) — они уходят прямо в `Runtime`, который ассистент собирает
на каждый ход, так что закоммиченные действия доставляются один раз, после
коммита генерации, ровно как в обычном прогоне:

```python
async def dispatch(context, action):
    await send_notification(action.data.payload)

app.chat(..., dispatcher=dispatch)
```

Без него записанный `PendingAction` остаётся `pending` (runtime предупреждает),
пока что-нибудь его не дренирует — см. раздел про outbox в
[устойчивости](durability.md).

## Рецепт разговора

`ConversationMessage` — канонический артефакт `role`/`text`/`turn`/`session_id`,
так что вы перестаёте лепить вручную `Question`/`Answer` плюс сборщик промпта.
`Conversation` обобщён над **вашей** моделью сообщения — подойдёт любая с
`role`/`text`:

```python
from reactifact.recipes.conversation import Conversation, ConversationMessage

conv = Conversation()                 # дефолтная модель
conv = Conversation(MyMessage)        # или своя (role/text/доменные поля)

conv.create_turn(ctx, "refund policy?", session_id="s1")
# ...агенты выполняются и пишут сообщение ассистента...
history = conv.transcript(ctx, window=20)   # list[providers.Message] для промпта
```

`transcript` рендерит поток в провайдерские `Message` (от старых к новым,
`window` оставляет последние N, `0` — пусто); `conversation_state` — payload
истории для `session_state=`; номера `turn` берутся от максимального
записанного, поэтому pruning их не сбрасывает. `add`/`create_turn` —
app-side хуки; внутри `Step` используйте `conv.add_effect(effects, ...)` или
возвращайте `Emit`.

**У большинства реальных приложений *разные* типы на две стороны** (`Question`
+ `FinalResponse`, `UserMsg` + `ChatReply`) с ключом корреляции и нетекстовым
payload ассистента. Для них — read-only `Transcript` + `MessageSpec`, которые
сливают несколько типизированных ходов по ролям и не трогают артефакты (эту
форму используют примеры `repair`/`devops`/`knowledge`, каждый задавая свой
`Transcript([...])` как `session_state=`):

```python
from reactifact.recipes.conversation import MessageSpec, Transcript

view = Transcript([
    MessageSpec(Question, "user"),
    MessageSpec(FinalResponse, "assistant", render=render_answer),  # contract JSON → проза
])
history = view.messages(ctx, window=20)      # list[providers.Message]
# app.chat(session_state=view.state)
```

`view.entries(ctx)` — более низкоуровневая форма: она возвращает
упорядоченные пары `TranscriptEntry(spec, artifact)`, поэтому шагу, которому
нужны сами артефакты (id, версии, metadata), не приходится заново сканировать
`Context`.

## Ограниченная память

Разговор растёт вечно, если его не ограничить. `ChatMemory` на `Chat`
подключает [рецепты памяти](recipes.md) за вас:

```python
from reactifact import Application
from reactifact.chat import ChatMemory

assistant = PIPELINE.to_application().chat(
    memory=ChatMemory(
        message_type=ConversationMessage,
        # message_types=[UserQuery, Answer],  # гетерогенный поток / marker-база
        keep=20,                 # держать последние 20 сырых сообщений (WindowPruner)
        # или, чтобы сжимать, а не отбрасывать:
        # summarize=my_summarize,      # (resources, previous_digest, stale) -> str | None
        # summary_type=Summary,        # артефакт дайджеста (нужно поле `text`,
        # build_summary=lambda t: Summary(text=t),   # либо свой builder)
        compact_commits=200,     # ещё и ограничить лог коммитов (Context.compact)
    ),
)
```

Используйте одну форму, не обе: pruning держит сырое окно; суммаризация
сворачивает выпавшее в растущий дайджест и удаляет исходные сообщения.
`compact_commits` ортогонален — он ограничивает *историю*
([Устойчивость и resume](durability.md)), а не рабочий набор, и не требует
`message_type`, поэтому `ChatMemory(compact_commits=…)` — самодостаточная
политика (безопасный выбор, когда сообщения коррелированы/типизированы, а не
плоский role/text лог, напр. отдельные типы `Question`/`Answer`).

Когда поток действительно состоит из нескольких типов артефактов, передайте
`message_types=[UserQuery, Answer]` — или marker-базу (`ChatMessage`), от
которой наследуются конкретные типы. Агент памяти просыпается на каждом
перечисленном типе (а для marker-базы — и на её наследниках), поэтому одно
окно ограничивает весь поток; `message_type` тоже принимает последовательность.

## Три вида памяти

Это разные жизненные циклы, а не альтернативы:

| Что | Где живёт | Время жизни | Для чего |
| --- | --- | --- | --- |
| История разговора | `SessionStore` + `Context` сессии | по `session_id`, до удаления | продолжить/воспроизвести поток; `history()` |
| Рабочее окно | `ChatMemory` (`WindowPruner` / `RollingDigestSummarizer`), `Context.compact` | живой `Context` | ограничить prompt/историю, чтобы она не росла бесконечно |
| Долговременные факты | `MemoryStore` (`recipes`) | namespace (`user:<id>`), TTL/`forget_source` | предпочтения и выученные факты между сессиями |
| Операционные трейсы | `TraceStore` | политика хранения | отладка/качество, не память пользователя |

`SessionStore` — *что было в этом разговоре*; `MemoryStore` — *что агент должен
помнить о пользователе*; `ChatMemory` — *сколько транскрипта держать в prompt*.
Не смешивайте их.

## Ходы с человеком в цикле

Ход может приостановиться для человека без спецмашинерии — вопрос это просто
эффект, а ответ — просто ещё один патч:

```python
# внутри шага
return Ask("Approve this estimate?", kind="approval")
# позже, вне шага (из API/обработчика), когда человек отвечает:
ctx.resume(question_id, "approved")   # эмитит update → агенты реагируют
```

Ожидающий вопрос — это состояние, поэтому он переживает рестарт как всё
остальное: клиент может вернуться с ответом на следующем ходу. См. примеры
`devops` и `repair`.

## Откат и возобновление

- **Продолжить** прерванный прогон: откройте сессию заново и `arun()` —
  отложенные триггеры восстановятся ([Устойчивость и resume](durability.md)).
- **Откатиться** к более ранней точке: `context.checkout(version)` (отказывает
  ниже baseline компакции) или `context.branch()` для альтернативы без
  изменения оригинала.
- **Изучить** ход: `context.diff(v1, v2)` показывает, что именно изменилось,
  `reactifact replay` восстанавливает *почему*.

## См. также

- [Устойчивость и resume](durability.md) — сессии, at-least-once, компакция.
- [Рецепты](recipes.md) — рецепты памяти и рецепт разговора.
- [`examples/chat`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat) — одно-модельный рецепт, запускается
  офлайн.
- [Quickstart](quickstart.md#3-a-session-persisted-chat-bot) — чат-бот в
  несколько строк.
