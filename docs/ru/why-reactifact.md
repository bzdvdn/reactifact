# Почему reactifact — одна модель от скрипта до агентного приложения

Это обоснование дизайна, а не перечень возможностей. reactifact даёт
небольшую Python-поверхность — типизированные модели, шаги, `Pipeline`,
внедряемые зависимости — и один runtime, который масштабируется от одного
скрипта до мультиагентного сервиса с сессиями, паузами для человека и
наблюдаемостью.

Не нужно рисовать граф. Нет императивного `Command`. Нет одного общего
`TypedDict`-состояния. Вы описываете данные и возможности; путь выводит
runtime.

## Всё приложение — это `Pipeline` + `Application`

Начните с типизированного шага и pipeline. Это уже полноценная исполняемая
программа:

```python
from pydantic import BaseModel
from reactifact import (
    Agent,
    Application,
    LLMProvider,
    Pipeline,
    RunConfig,
    RuntimeResources,
    step,
)
from reactifact.providers import from_env

class Question(BaseModel):
    text: str

class Answer(BaseModel):
    text: str

@step(reads=Question, produces=Answer)
async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.bind(Agent("answer", steps=[answer]), consumes=Question)

provider = from_env()
app = Application(pipeline, config=RunConfig(resources=RuntimeResources(llm=provider), traces=True))
result = app.run(Question(text="почему выросли расходы во Q2?"))
```

`Pipeline` владеет определением: типизированным контрактом, bindings,
ветками и стадиями. `Application(pipeline)` валидирует определение и замораживает его; приложение
запускает его, а `app.pipeline` остаётся доступным для
интроспекции. Одно и то же приложение можно запускать по-разному:

```python
app.run(seed)                 # один запрос, один RunResult
await app.arun(seed)          # асинхронная форма
app.http()                    # FastAPI: /run, /stream, /docs, /contracts
chat = app.chat(store="sessions.db")
await chat.invoke("а в следующем месяце?", session_id="u1")
```

Отдельного «фреймворк-приложения» нет, и переписывать код при превращении
скрипта в HTTP-сервис или разговор не нужно.

## Типы — это контракт

Шаг объявляет, что читает и что производит; его параметры и результат —
обычные Python/pydantic-модели:

```python
@step(reads=(Question, Table, Policy), produces=Answer)
def answer(
    question: Question,
    table: Artifact[Table],
    policy: Artifact[Policy],
) -> Answer:
    ...
```

Runtime проверяет результат по `produces`, коммитит его как типизированный
артефакт и будит следующий шаг. `Application(pipeline)` до запуска проверяет,
что у каждого входа есть producer или объявленный seed, а редактор/mypy видят
те же модели, что и вы.

В этом практическая разница с stringly-typed состоянием агента: нет
`state["some_key"]`, нет вопроса «какая сегодня форма у dict?» и нет
контракта, спрятанного за `Any` и видимого только в рантайме.

Входы тоже интроспектируемы. `Read.by_field`/`Read.by_status` строят
декларативный `Condition` (`status == "ready"`), `Read.where(...)` собирает
дерево, а `read.describe()` возвращает структурный `ReadSpec`. Контракты и UI
показывают условие, а не непрозрачную lambda, а тело шага остаётся без ручной
фильтрации.

## Injection, а не глобалы

Шаги получают зависимости по типу: настроенный провайдер, каталог, клиент,
`Human`, `Outbox`, `Progress`, `CurrentRequest`. Вы регистрируете их один раз
в `RuntimeResources`; тесты подменяют их без monkeypatching:

```python
@step(reads=Question, produces=Answer)
async def answer(
    question: Question,
    llm: LLMProvider,
    catalog: Catalog,
    progress: Progress,
) -> Answer:
    progress("Смотрю каталог…")
    price = catalog.price(question.text)
    text = await llm.reply(user=f"{question.text}\nцена: {price}")
    return Answer(text=text or "")
```

```python
from reactifact import Application
resources = RuntimeResources(llm=provider)
resources.register(Catalog, Catalog("prices.csv"))

app = Application(pipeline, config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())       # тесты, локальные фейки
```

Это та же идея, что зависимости FastAPI, только HTTP не становится центром
дизайна. В tools неоднозначную зависимость можно пометить
`Annotated[T, Inject()]` (или `Depends()`); шагам обычно маркер не нужен.

Тот же типизированный путь покрывает значения, которые не уникальны по типу:
два инстанса одного класса, список провайдеров, callable или скаляр. Дайте
значению `ResourceKey` и запросите его через `Annotated[T, FromKey(KEY)]` —
обёртка ради инъекции не нужна:

```python
from typing import Annotated
from reactifact import FromKey, ResourceKey

PRIMARY = ResourceKey[Store]("primary")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")

store: Annotated[Store, FromKey(PRIMARY)]
providers: Annotated[list[DocumentProvider], FromKey(PROVIDERS)]
```

Type-based injection остаётся дефолтом. Отсутствующий обязательный сервис
падает с `MissingResourceError`, а не получает артефакт молча; `T | None` —
явная optional-зависимость с честным `None`.

## Без `Command`

Графовый фреймворк часто хватается за `Command(goto=...)`, условные рёбра или
interrupt/resume API, когда путь не фиксирован. reactifact делает эти случаи
данными:

- binding просыпается на `Consume(Type)`;
- `Pipeline.branch(on=..., key=..., cases=...)` направляет событие в один case;
- `Pipeline.stage(...)` — явный барьер, только когда порядок действительно
  последовательный;
- пауза для человека — артефакт `PendingQuestion`: `human.ask(...)` внутри
  шага, затем `ctx.resume(question_id, answer)` из API (или следующий ход
  `Chat` с `resume_pending=True`);
- цикл — цикл артефактов, ограниченный `Budget` (и объявленный через
  `allow_cycles`, когда он ожидаемый).

Нет императивной инструкции «перейди в узел X», которую надо синхронизировать
с состоянием. Состояние и есть поток управления.

## Без одного `TypedDict`-состояния

Типичный граф LangGraph проносит через узлы один общий объект состояния
(часто `TypedDict`). Это удобно для небольшого фиксированного workflow, но
каждый узел видит и может менять всё, форма состояния — факт рантайма, а
провенанс приходится добавлять самому.

reactifact хранит `Context` из **типизированных артефактов**:

| Состояние в духе LangGraph | reactifact |
| --- | --- |
| один общий объект, часто `TypedDict` | много типизированных артефактов, у каждого id/version |
| узел читает/меняет ключи | шаг объявляет типизированные входы (`Artifact[T]`, `list[Artifact[T]]`) |
| форма проверяется конвенцией/тестами | pydantic-валидация на коммите + статическая проверка контракта |
| «кто это изменил?» — по логам | связи провенанса встроены в коммит |
| каждый узел видит всё состояние | каждый шаг видит только объявленное |
| параллельные записи требуют reducers/координации | несколько producer'ов одного типа — норма |

Это **не** значит «никогда не используйте одну модель». Если ваш домен
действительно один документ — моделируйте его одним артефактом. Разница в
том, что runtime не заставляет каждый шаг тащить весь мир и может дать
каждому артефакту собственную версию, идентичность и историю.

Поэтому branch/merge и replay практичны: `context.branch()` форкает
типизированное состояние, `merge()` возвращает его, а `diff()`/`checkout()`
работают с артефактами, а не с непрозрачным словарём.

## Эффекты, а не мутация

Шаг не меняет общее состояние на месте. Он возвращает типизированный
результат или пишет в `Effects`; runtime собирает весь набор в один атомарный
патч — либо применяется всё, либо ничего.

```python
@step(reads=Doc, produces=Answer)
def answer(doc: Doc, effects: Effects) -> Answer:
    evidence = effects.create(Evidence(text=doc.text))
    answer = effects.create(Answer(text=doc.text), links=(("supported_by", evidence),))
    return answer
```

`human.ask(...)`, `outbox.act(...)` и progress-сообщения — тоже эффекты.
Патч коммитится вместе с reads/writes/relations, поэтому replay и провенанс
не зависят от отдельного слоя логирования.

## Одна модель — любой масштаб

Смысл не в том, что каждому приложению нужны все возможности. Смысл в том,
что одни и те же примитивы покрывают и маленький, и большой случай:

| Задача | Те же строительные блоки |
| --- | --- |
| скрипт или job | `@step` + `Pipeline` + `Application(pipeline).run()` |
| HTTP-сервис | то же приложение + `app.http()` / `app.router()` |
| разговор | то же приложение + `app.chat(store=...)` |
| несколько агентов | `Agent` + `Binding` + `Pipeline.bind`/`mount` |
| routing по полю | `Pipeline.branch(on=..., key=...)` |
| строгий порядок | `Pipeline.stage(...)` |
| RAG / tools | рецепты + `@tool` + типизированные источники |
| подтверждение человеком | `human.ask` + `PendingQuestion` |
| долгие сессии | `SessionStore` + replay |
| оценка / эксплуатация | `ScenarioLab`, traces, metrics, online eval |

Нет «простого режима», который потом придётся заменить «продвинутым».
Pipeline из одного шага — всё ещё pipeline; добавление агента, ветки или
сессии не меняет модель.

## Всё в одном месте

Обычный агентный стек — это несколько продуктов, склеенных вместе: графовый
runtime, отдельный сервис трейсов, eval-харнесс, векторная база, планировщик и
тонкий прикладной слой. reactifact поставляет эти части как одну библиотеку с
одной моделью данных:

| Слой | Что уже есть |
| --- | --- |
| **Агенты** | `Step`/`@step`, `Agent`, `Binding`, `Pipeline`; реактивное планирование, ветки, стадии |
| **Инструменты и interop** | `@tool`, tool loops, MCP client/server, A2A (опциональные extras) |
| **Сессии и чат** | `SessionStore`, `Chat`, streaming/history, HITL-ходы |
| **Трейсы и метрики** | `Tracer`/`TraceStore`, spans, reads/writes, LLM/tool-вызовы, дашборд, OTLP/Langfuse, metrics |
| **Оценка** | `ScenarioLab`, `Dataset` + детерминированные метрики + LLM-судьи, online eval, `reactifact check` |
| **Знания** | опциональный `reactifact.knowledge`: коннекторы → чанки → гибридный поиск → индексы (SQLite/Qdrant/…), `IndexSource` |
| **Durability и replay** | коммиты, checkpoints, `SessionStore`, `replay`, `branch`/`merge`, детерминированный `context_hash` |
| **Безопасность и контроль** | бюджеты, повторы, guardrails, authz, квоты, HITL |
| **Транспорты** | CLI, FastAPI, daemon, MCP, A2A; `app.http()`, `app.chat()` |

Они разделяют один `Context`, артефакты, outcomes и конфиг, поэтому трейс
чат-хода — это тот же запуск, который оценивает eval, а сценарий — тот же
pipeline, который вы отдаёте в прод. Опциональные части (FastAPI, Postgres,
Qdrant, MCP, A2A) — это extras с ленивым импортом, поэтому ядро остаётся
dependency-light.

Смысл не в том, что все возможности обязательны; смысл в том, что когда
понадобится следующая, не нужно брать второй фреймворк и заново
инструментировать приложение.

Приложение уже несёт транспорты: превратить pipeline в чат или задачу по
расписанию — это вызов метода, а не переписывание:

```python

chat = app.chat(store="sessions.db")
chat.http()                       # сессии + SSE + history + traces

http = app.http()                 # typed /run, SSE /stream, /docs
app.daemon(seed_source=next_tick, interval=60).serve()
```

Тот же pipeline можно отдать как MCP-tool, CLI-команду или фоновый daemon;
`reactifact.quick` остаётся однострочным входом для небольших скриптов.

## Что вы получаете

| Свойство | На практике |
| --- | --- |
| **Типизированное состояние** | `Claim`, `Evidence`, `Answer`, `Calculation` — схемы, а не строки сообщений |
| **Провенанс** | каждый производный артефакт связан с входами; ответ проверяем без чтения промпта |
| **Версионируемая история** | каждый запуск — коммит: `diff`, `at`/`checkout`, `branch`, трёхсторонний `merge`, детерминированный replay |
| **Реактивное планирование** | следующий шаг следует из существующих артефактов, а не из перерисованных рёбер |
| **Детерминизм там, где важно** | расчёты остаются кодом; LLM рассуждает и пишет |
| **Продовые механизмы** | бюджеты, повторы, guardrails, авторизация, подтверждение человеком и квоты — возможности рантайма |
| **Наблюдаемость** | traces, spans, вызовы инструментов, токены/стоимость, метрики, online eval |
| **Тестируемость** | `ScenarioLab`, `FakeLLM`, record/replay, `test_client()` |
| **Тонкий прикладной слой** | `Pipeline`, `Application`, `Chat`, `@tool`; без «фреймворк-приложения» |
| **Без lock-in** | dependency-light ядро; FastAPI/Postgres/MCP/векторные хранилища — опциональные extras |

## Граф всё равно есть — вы его просто не рисуете

Под капотом всегда есть граф зависимостей: шаги — узлы, `reads` и
закоммиченные артефакты — рёбра, runtime по нему идёт. Разница в **авторстве**.
Графовый фреймворк просит написать рёбра; reactifact выводит их из
типизированных входов шагов и реально существующих артефактов, поэтому они не
расходятся с кодом.

Когда workflow действительно фиксирован, выразите его стадиями/ветками и
работайте дальше. Утверждение — «не нужно рисовать граф», а не «графа нет».

## Когда reactifact не подходит

- **Действительно фиксированный скрипт.** Если последовательность никогда не
  зависит от данных, обычная функция проще любого агентного фреймворка.
- **Нужна managed-платформа сегодня.** reactifact — библиотека: нет hosted
  execution, админ-UI и enterprise-поддержки.
- **Нужна большая готовая экосистема.** У LangGraph и CrewAI больше интеграций
  и production-историй; reactifact намеренно маленький и code-first.
- **Не важны детерминизм, провенанс и аудит.** Если достаточно «модель как-то
  разобралась», церемония ничего не покупает.

Всё остальное — ассистенты, которые собирают доказательства, проверяют
утверждения, считают, соблюдают бюджеты, спрашивают человека и допускают
аудит, — это и есть случай reactifact.
