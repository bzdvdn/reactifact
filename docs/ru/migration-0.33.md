> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Переход на reactifact 0.33.0

0.33 — релиз, который приводит модель авторинга в порядок. **`Agent` — это
то, что вы пишете и монтируете**, входы шага берутся из его **типизированных
параметров**, а метаданные `Select` в `Annotated[...]` решают, какие артефакты
видит параметр. Старого разделения на «чистую работу» и отдельную обёртку
пробуждения больше нет: один `Agent` несёт шаги, `consumes` и политику.

## `Agent` владеет контрактом пробуждения

`Agent` принимает всё, что нужно группе — шаги, `consumes`, политику — и
`consumes` обязателен в authoring-flow:

```python
from reactifact import Agent, Consume

answer = Agent(
    steps=[Scout(), Answerer()],
    consumes=[Consume(Question)],
    name="answer",
    retry=RetryPolicy(max_attempts=2),
)
pipeline.mount(answer)
```

`pipeline.agent(step, consumes=...)` / `pipeline.agent(steps=[...], consumes=...)`
создаёт `Agent` и добавляет его; `pipeline.mount(agent)` добавляет готовый
agent или fragment.

`Select`/`SelectSpec` — новые в 0.33; в 0.32 использовались `Read`/`ReadSpec`.

## Входы шага — аннотации

`@step(select=...)`, `@step(select=...)`, `Step.reads` и `Step.needs` — legacy-алиасы; канон — типизированные параметры и `select=`. Объявляйте входы на `run`/функции:

```python
# было
@step(select=Question, produces=Answer)
async def answer(question: Question) -> Answer: ...

# стало
@step(produces=Answer)
async def answer(question: Question) -> Answer: ...
```

`Select` нужен только когда дефолтный выбор не подходит:

```python
from typing import Annotated
from reactifact import Event
from reactifact._step import Select, step

@step(produces=Answer)
async def answer(
    question: Question,
    policy: Annotated[Doc, Select.by_field("kind", "policy")],
    docs: Annotated[list[Doc], Select.all()],
    history: Annotated[list[Artifact[Answer]], Select.all().unscoped()],
) -> Answer: ...

@step(produces=())
async def after_delete(
    event: Annotated[Event, Select.after_delete(Scratch)],
) -> None: ...
```

`Select.by_status`, `Select.where`, `Select.on_create`, `Select.on_update`,
`Select.after_delete` и `Select.idempotent` заменяют старые формы `Read`.
Задайте `Step.on`, а параметр оставьте обычным.

## `Step[T]` удалён

Используйте обычную форму с `produces` или return-аннотацией:

```python
class Build(Step):
    produces = (Report,)

class Compose(Step):
    async def run(...) -> Answer: ...
```

`Step(Foo)` и `@step(Foo)` остаются для конструкторной/декораторной формы:
используйте их для программного объявления output'а, а не как рекомендуемый
стиль class-step. Для класса предпочитайте `produces=(Foo,)` или
`run() -> Foo`. Generic-рецепты (`StatusMachine[Model]`,
`TurnContextStep[Payload]`, `WindowSummarizer[M, S]`) остаются generic; удалён
только `Step[Foo]`.

`Latest[T]` тоже удалён; ambient reads используют `Annotated[T, Latest()]`,
который сохраняет тип параметра как `T` для type checkers.

## `produces` следует из return-аннотации

`produces=` теперь необязателен. `@step` и `Step` выводят его из
return-аннотации:

```python
@step
async def answer(question: Question) -> Answer: ...          # (Answer,)

@step
async def answer(question: Question) -> Emit[Answer]: ...    # (Answer,)

@step
async def archive(ticket: Ticket) -> Edit: ...               # ()

@step(produces=(Project, ChatReply))
async def stage(project: Project, effects: Effects) -> None: ...
```

`Emit[T]`/`Ensure[T]` generic; `Edit`/`Drop`/`Relate` выводят отсутствие
create-типов. `produces=` остаётся для effects (`-> None`), `-> Patch` и
голых `Emit`/`Ensure`.

## `Ask`, `Act`, `Resume` и `Handle[T]`

`Human`/`Outbox` удалены из публичного API. HITL/outbox — return-style
инструкции из `reactifact.interaction`:

```python
from reactifact.interaction import Act, Ask, Resume

@step
def approve(question: Question) -> Ask:
    return Ask("Deploy to production?", kind="approval")

@step
def notify(ticket: Ticket) -> Act:
    return Act("notify", key=f"notify:{ticket.id}", payload={"to": ticket.email})
```

`Ask` выводит `PendingQuestion`, `Act` — `PendingAction`, `Resume` — без
create-типов. Вызывайте `.apply()`, если шагу нужен `Handle` до коммита:

```python
@step
def approve(question: Question) -> Handle[PendingQuestion]:
    return Ask("Deploy?", id=f"ask:{question.id}").apply()
```

Возвращённый `Handle[T]` тоже выводит `produces` и является no-op при
применении (эффект уже записан). Он комбинируется с другими инструкциями в
tuple/list.

## Авто-provenance следует за гейтящими входами

`@step(provenance=...)` линкует созданные артефакты к входам, которые реально
разбудили шаг: trigger плюс гейтящие `Select`-входы. При `Step.on` каждый
не-триггерный параметр — окружающий контекст, а не причина, поэтому
автоматически не линкуется; добавьте явный `link`/`Relate` (или
`Emit(links=...)`), если это настоящее evidence. Шаг без гейтящих входов
линкует все разрешённые входы.

## `Read` и `ReadSpec` удалены

`reactifact/read.py` удалён. Импортируйте `Select`/`SelectSpec`:

```python
from reactifact._step import Select, SelectSpec, Step, step
```

`Select.describe()` возвращает `SelectSpec` для контрактов и UI.

## `Consume` — единственный контракт пробуждения

`Consume` на agent'е решает, когда стартует группа. Он сохраняет
`Consume.by_field`/`by_status`, lifecycle-формы, `IdempotentConsume`,
`JoinConsume` и `AbsentConsume`. `Consume(..., wakes=False)` — legacy escape
hatch: новый код не включает тип в `consumes` и задаёт `Step.on` для
реакции шага.

Задайте `Step.on`, а параметр оставьте обычным. Если значение нужно только прочитать и не включать во входной набор,
используйте `Annotated[T, Latest()]`; явная форма истории — `Select.all().unscoped()`.

## `Step.on`: фильтры без аннотаций на параметрах

`Agent.consumes` решает, что будит агента. Шаг может сузить это до
подмножества через фильтр реакции на уровне шага. Канон — сам тип артефакта:

```python
class PolicyStep(Step):
    on = Doc
    produces = (PolicyReply,)

    async def run(self, doc: Doc, turn: TurnContext | None) -> PolicyReply:
        ...
```

`doc` — это сработавший `Doc`; `turn` — latest-read, потому что его тип не
trigger. Используйте `Step.on`.
Если типу нужен фильтр или lifecycle, используйте `Select[T]`:

```python
on = Select[Doc].by_field("kind", "policy")
on = Select[Doc].on_create()        # то же, что Doc, но только create
```

`Select[Doc]` без фильтра эквивалентен `on = Doc`. Безымянный
`Select.by_field(...)` в `on` отклоняется: укажите тип или `Select[Doc]`.

`on` принимает кортеж, когда шаг реагирует на несколько фильтров. Разные типы
объединяются в один wake-set через OR, поэтому один шаг может независимо
обрезать события `Doc` и `Turn`:

```python
class PolicyTurnStep(Step):
    on = (
        Select[Doc].by_field("kind", "policy"),
        Select[Turn].by_field("kind", "user"),
    )

    async def run(self, doc: Doc | None, turn: TurnContext | None) -> PolicyReply:
        ...
```

Любое событие, подходящее под один из фильтров, будит шаг; незаполненные
параметры читаются как latest (или `None` для `T | None`). Для AND внутри
одного типа используйте `.where(...)`, для OR — несколько `Select` в кортеже.

`Join(...)` — это AND разных типов: шаг запускается, только когда для одного
ключа корреляции существуют все части.

```python
class ApprovalStep(Step):
    on = Join(
        Select[Report].by_field("kind", "report"),
        Select[Question].by_field("kind", "question"),
        key=lambda data: data.thread_id,
    )
    produces = (Approval,)

    async def run(self, report: Report, question: Question) -> Approval:
        ...
```

`Join` возвращает `CorrelatedConsume`, поэтому `Step.on` принимает его
напрямую. Типизированные параметры, чей тип входит в join, резолвятся из той
же группы, которая разбудила шаг; остальные остаются latest-read. Для joined-
параметров `scope=` не нужен. Кортеж в `on` по-прежнему OR; `Join` — это AND.
Низкоуровневые `JoinConsume`, `AbsentConsume` и `CorrelatedConsume` остаются
доступными. `Select` на параметре теперь отвечает только за то, *какой*
артефакт прочитать, а не за пробуждение шага.

`Latest[T]` удалён; используйте typing-friendly `Annotated[T, Latest()]` для
ambient read. Новый код использует `on` + обычные reads.

## Проводка Pipeline

`pipeline.bind` удалён. Используйте `pipeline.agent(...)` для создания agent'а
или `pipeline.mount(...)` для готового `Agent`/фрагмента. `mount` готового
`Agent(steps=...)` без `consumes=` — это `TypeError`: wake-контракт в
pipeline-авторинге явный. Сырые `Step` по-прежнему могут выводить triggers, а
низкоуровневый конструктор `Runtime(steps=...)`/`Agent(steps=...)` сохраняет
старое поведение.

## ScenarioLab принимает Application

`ScenarioLab(application)` — единственная форма. Ресурсы, бюджет и
concurrency живут в `Application`/`RunConfig`; lab оставляет `mode=`, запись,
изоляцию и инъекцию сбоев. Pytest-фикстура `scenario_lab` тоже принимает
`Application`.

`RunConfig.resources` принимает zero-argument тестовую фабрику
(`lambda: RuntimeResources()`) наряду с формой `ResourceContext`.

## Пакеты

`reactifact._step` экспортирует `Step`, `Select`, `SelectSpec`, `Join` и `step`.
`reactifact.agent` экспортирует `Agent`, `ToolUseAgent` и `HITLToolAgent`. Канонический импорт — `from reactifact import Agent`; старый
пакет `reactifact.agent` и декоратор `@agent` удалены.

## Контракты называют единицу `Agent`

`ContractReport.agents` — канонический вид; JSON-ключ — `agents`.
`describe_contracts(agents=...)` и `create_contracts_router(agents=...)` —
единственные варианты.

## `StructuredGenerateAgent` удалён

Вызывайте `structured_llm` внутри обычного шага и возвращайте модель или
`Ensure` со стабильным id:

```python
@step(produces=Sentiment)
async def classify(question: Question, llm: LLMProvider) -> Ensure | None:
    result = await structured_llm(llm, schema=Sentiment, user=question.text)
    if result is None:
        return None
    return Ensure(result, id=f"sentiment:{question.id}")
```

## Что не изменилось

- `Context`, артефакты, эффекты, провенанс и протокол runtime.
- Исполнение `Application`/`RunConfig`, chat, HTTP, daemon и MCP-транспорты.
- `Pipeline.branch`, `Pipeline.stage` и `Application.chat`.
