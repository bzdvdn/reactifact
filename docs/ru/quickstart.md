# Быстрый старт — три реальных приложения

Эта страница ведёт от `Flow` из одной ноды к трём практическим формам:
типизированный LLM-шаг, агент с инструментами, поиск по документам и чат с
сессиями. Все актуальные примеры используют typed `Flow` API.

## Установка и шаблон через uv

```bash
uv init my-agent && cd my-agent
uv add reactifact                 # ядро + CLI; FastAPI остаётся опциональным
uv run reactifact skills install  # научить coding-агента модели
```

Или начните с шаблона без web и API-ключа:

```bash
uvx reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:flow "hello"
uv run reactifact trace
```

`run` пишет `.reactifact/traces.db`, `trace` показывает последний запуск.
Встроенное демо без API-ключа:

```bash
uv run reactifact demo
uv run --with "reactifact[web]" reactifact demo --web
```

Для web-приложения:

```bash
uv add "reactifact[web]"
uv run reactifact new app my-app
cd my-app && uv sync
cp .env.example .env
uv run reactifact dev
```

`reactifact dev` запускает приложение с reload и печатает URL приложения,
`/contracts` и `/traces`. `reactifact new daemon` генерирует scheduled-runner.
Оба шаблона выставляют импортируемое определение Flow, так что `validate`,
`contracts` и `trace --wiring` видят то же определение, которое исполняет app.

Daemon-цикл доступен и как библиотека:

```python
# not-run: illustrative — flow/next_tick из вашего приложения
import asyncio

from reactifact import RunConfig

app = flow.compile(config=RunConfig(traces=True))


async def serve() -> None:
    async with app:  # закрывает ресурсы, которыми владеет app
        await app.daemon(
            seed_source=next_tick,
            interval=60,
        ).serve()


asyncio.run(serve())
```

## Одно определение: `Flow` + `Application`

`Flow` — объект авторинга и определение. `flow.compile()` валидирует граф и
возвращает `Application`, который владеет ресурсами, бюджетом, трейсингом и
исполнением; на каждый запуск создаётся свежий `Context`.

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)

app = flow.compile(config=RunConfig(traces=True))
result = app.run(Question(text="what is the Q2 variance?"))

answer_artifact = result.latest(Answer)
assert answer_artifact is not None
print(answer_artifact.data.text)
print(result.sources(answer_artifact))
print(result.hash)
```

Async-варианты: `arun(seed)` и `astream(seed)`; для готового контекста —
`run_context(ctx)` / `arun_context(ctx)` / `astream_context(ctx)` или
`app.runtime(ctx, ...)`. `result.context` остаётся для branch/merge, replay и
тестов.

Ноды могут получать ресурсы по типу; тесты подменяют их без пересборки Flow:

```python
# not-run: illustrative — LLMProvider настроен в RuntimeResources
from reactifact import RuntimeResources
from reactifact.providers import LLMProvider


async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")


resources = RuntimeResources(llm=default_llm)
app = flow.compile(config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())
```

Для долгоживущих ресурсов используйте lifespan:

```python
# not-run: illustrative
from contextlib import asynccontextmanager
from reactifact import RunConfig


@asynccontextmanager
async def lifespan():
    yield build_resources()
    await close_resources()


async with flow.compile(config=RunConfig(lifespan=lifespan)) as app:
    result = await app.arun(Question(text="..."))
```

Тесты получают in-memory trace store и изолированные overrides:

```python
# not-run: illustrative — flow выше
client = flow.compile().test_client()
client.override(LLMProvider, FakeLLM())
result = client.run(Question(text="..."))
client.close()
```

## Чат в несколько строк

`app.chat()` открывает типизированный chat-фасад: входы/выходы из Flow, сессии
сохраняются, streaming/history готовы.

```python
# not-run: illustrative — flow/question/answer выше
chat = flow.compile().chat(store="sessions.db")

reply = await chat.invoke("why is checkout down?", session_id="u1")
async for event in chat.stream("and now?", session_id="u1"):
    ...
```

`seed_factory(text, session_id, request)` задаёт метаданные приложения;
`per_turn(text, session_id, request)` — async context manager для turn-scoped
переменных/cleanup. `chat.router()` возвращает FastAPI `APIRouter` (SSE +
history), `chat.test_client()` — копию с in-memory store и traces. Ожидающий
`PendingQuestion` отдаётся как `waiting: true`; с
`app.chat(..., resume_pending=True)` следующее сообщение пользователя становится
ответом, отдельный HITL endpoint не нужен. Настройки runtime — в
`flow.compile(config=RunConfig(...))`, не в `Chat`.

Для HTTP-чата:

```python
# not-run: illustrative — chat выше
from reactifact.web import ChatRoutes

http_app = chat.http(
    routes=ChatRoutes(
        invoke="/chat",
        stream="/chat/stream",
        history="/chat/history",
        clear="/chat/clear",
        history_messages=True,
    )
)
```

`/docs`, `/api/contracts` и `/api/traces` тоже монтируются; `reactifact dev`
поднимает их.

## Маленькие типизированные ноды

Нода Flow — обычный sync или async callable. Аннотируйте входы и тип возврата;
соединяйте порты явно:

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def scout(question: Question) -> Evidence:
    return Evidence(text=f"about {question.text}")


def compose(question: Question, evidence: Evidence) -> Answer:
    return Answer(text=f"{question.text}: {evidence.text}")


flow = Flow("qa")
question = flow.input(Question)
evidence = flow.node(scout, inputs={"question": question}, name="scout")
out = flow.node(
    compose,
    inputs={"question": question.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(out)
```

Возврат модели создаёт артефакт, `Artifact(..., id=...)` — стабильный id,
`Linked(...)` — явный провенанс, `Updated(...)` — оптимистичное обновление,
`Deleted(...)` — удаление scratch, `Human[T]` — HITL, `Outbox(...)` — внешний
side effect. Для типовых паттернов используйте builder'ы из `reactifact.recipes`
(`llm_step`, `add_search_sources`, `add_materialize_doc`, `add_turn_context`,
`add_router`, …).

## Одна команда: `check`

```bash
reactifact validate app.flow:build_flow --strict
reactifact contracts app.flow:build_flow --format table
reactifact graph app.flow:build_flow
reactifact check app.flow:build_flow --evals evals/qa.json --overall 0.8
reactifact dev app.flow:build_flow
```

CLI принимает `Flow`, zero-arg фабрику (`module:build_flow`) или
`Application`/скомпилированный Flow.

## HTTP в одну строку

```python
# not-run: illustrative — app это скомпилированный Flow
http = app.http()            # /run, /stream, /docs, /contracts, /traces
```

## 0. Быстрый рецепт типизированного LLM-шага

`llm_step` монтирует один structured LLM-вызов на Flow — типизированный
source-порт → типизированный output-порт, стабильный id и `derived_from` по
умолчанию:

```python
from pydantic import BaseModel
from reactifact import FakeLLM, Flow, RuntimeResources
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Summary(BaseModel):
    text: str


flow = Flow("summarize")
question = flow.input(Question)
summary = llm_step(
    flow,
    source=question,
    output=Summary,
    system="Summarize in one sentence.",
    prompt=lambda q: q.text,
    name="summary",
)
flow.output(summary)

result = flow.run(
    Question(text="Reactifact stores typed artifacts."),
    resources=RuntimeResources(
        llm=FakeLLM('{"text": "Typed artifacts are stored."}')
    ),
)
assert result.latest(Summary) is not None
```

Для кастомного тела ноды возьмите `context: Context` или инжектированный
`LLMProvider` и вызовите `structured_llm` / `llm_reply`. Для инструментов и HITL
используйте `create_tool_agent`.

## 1. Агент с инструментами (и HITL)

```python
# not-run: illustrative — Question/Answer и tools ваши типы
from reactifact import Flow, tool
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


@tool
async def lookup(query: str) -> str:
    """Look up a fact in the knowledge base."""
    return f"fact:{query}"


async def build_answer(answer: ToolAnswer) -> Answer:
    return Answer(text=answer.text)


flow = Flow("agent")
question = flow.input(Question)
reply = create_tool_agent(
    flow,
    name="assistant",
    source=question,
    output=Answer,
    system="Use lookup before answering.",
    tools=[lookup],
    finish=build_answer,
    hitl=True,
    max_steps=4,
    max_asks=1,
)
flow.output(reply)
```

`hitl=True` разрешает уточнения (`PendingQuestion(kind="clarify")`) и
подтверждение `destructive=True` инструментов (`kind="approve"`). `hitl=False`
использует blocking-loop без destructive-инструментов. Кастомный tool-loop внутри
ноды может использовать `reactifact.tools.ToolLoop`.

## 2. Поиск по своим документам

Источники — это capability: `FileSystemSource`, `CSVSource`, `WebSource` или
`IndexSource` поверх `reactifact.knowledge`. `add_search_sources` создаёт
ранжированные идемпотентные `SourceRef`-артефакты; `add_materialize_doc` лениво
разрешает ссылку с провенансом `materialized_from`:

```python
from pydantic import BaseModel

from reactifact import Artifact, Context, Flow, RuntimeResources
from reactifact.recipes import add_materialize_doc, add_search_sources, keyword_score
from reactifact.sources import FileSystemSource


class Question(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


class Answer(BaseModel):
    text: str
    sources: list[str] = []


flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(flow, source=question, limit=3, name="search")
docs = add_materialize_doc(flow, source=refs, doc_type=Doc, name="resolve")


async def answer(context: Context, doc: Artifact[Doc]) -> Answer:
    sources = context.related(doc.id, "materialized_from")
    return Answer(
        text=doc.data.text.strip(),
        sources=[s.data.locator for s in sources],
    )


answers = flow.node(answer, inputs={"doc": docs}, name="answer")
flow.output(answers)
app = flow.compile(validate=False)


def main():
    resources = RuntimeResources(
        # ключ словаря и source_id= должны совпадать
        sources={
            "docs": FileSystemSource(
                "./docs", source_id="docs", scorer=keyword_score
            )
        },
    )
    ctx = Context(resources=resources)
    ctx.create(Question(text="what is your refunds policy?"))
    app.run_context(ctx)
    a = ctx.latest(Answer)
    print("answer:", a.data.text if a else None)
    print("sources:", a.data.sources if a else None)


main()
```

Две ловушки, которые обходит этот скелет: передавайте `scorer=keyword_score` для
учёта стоп-слов и делайте `source_id=` равным ключу словаря в
`resources.sources`, чтобы `add_materialize_doc` нашёл источник по `SourceRef`.

**Полная версия**: `examples/knowledge` — файловые и CSV-источники, извлечение
evidence, проверка claim, детерминированные расчёты, skills и session chat.

### Когда нужна ингестия корпуса

`FileSystemSource` — stateless лексический источник по `.md`/`.txt`. Для
поддерживаемого корпуса (PDF/XLSX/PPTX/XML), инкрементального состояния,
object stores и страницы jobs используйте `reactifact.knowledge`:

```bash
uv add "reactifact[knowledge,knowledge-office,knowledge-xml]"
reactifact knowledge sync myapp.knowledge:REGISTRY --source docs   --state var/knowledge/state.json --jobs-db var/knowledge/jobs.sqlite3
```

## 3. Чат с сохранением сессий

Используйте `flow.compile().chat(store=...)` для сессий и streaming или `Chat`
непосредственно вокруг скомпилированного Flow/Application. Политики памяти
настраиваются через `ChatMemory` (`keep`, `summarize`, `compact_commits`);
низкоуровневые builder'ы — `add_window_pruner` /
`add_rolling_digest_summarizer`.

```python
# not-run: illustrative
from reactifact import Chat, SessionStore
from reactifact.chat import ChatMemory
from reactifact.checkpoints import SQLiteKVBackend

store = SessionStore(SQLiteKVBackend("sessions.sqlite3"))
chat = Chat(
    pipeline=flow.compile(validate=False),
    reply=lambda ctx, msg_id: {"reply": latest_text(ctx)},
    store=store,
    memory=ChatMemory(message_type=Message, keep=40, compact_commits=100),
)

async with chat:
    reply = await chat.invoke("hello", session_id="u1")
    async for event in chat.stream("summarize the thread", session_id="u1"):
        ...
    await chat.session("u1")
```

## Production-форма: FastAPI-шаблон

`reactifact new app my-app` даёт settings-driven LLM/бюджет, auth, сессии, SSE,
трейсы, `/contracts` и `reactifact dev`; `reactifact new daemon` — scheduled
runner. Оба хранят граф в импортируемом модуле, а настройки runtime — в
`RunConfig`.

## Куда дальше

- Модель и аргументация: [Концепции](concepts.md), [Зачем reactifact](why-reactifact.md).
- Паттерны и рецепты: [Patterns](patterns.md), [Рецепты](recipes.md).
- Production: [Наблюдаемость](observability.md), [Долговечность](durability.md),
  [Тестирование](testing.md), [Оценка](eval.md).
