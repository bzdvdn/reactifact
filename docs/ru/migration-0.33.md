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
agent или fragment. `pipeline.bind` остаётся алиасом.

## Входы шага — аннотации

`@step(reads=...)`, `@step(needs=...)`, `Step.reads` и `Step.needs` уходят из
документированной модели авторинга. Объявляйте входы на `run`/функции:

```python
# было
@step(needs=Question, produces=Answer)
async def answer(question: Question) -> Answer: ...

# стало
@step(produces=Answer)
async def answer(question: Question) -> Answer: ...
```

`Select` нужен только когда дефолтный выбор не подходит:

```python
from typing import Annotated
from reactifact import Event, Select, step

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

`Select.data_only()` помечает типизированный вход, который собирается, но не
гейтит шаг (старый «read-only input»). `Select.by_status`, `Select.where`,
`Select.on_create`, `Select.on_update`, `Select.after_delete` и
`Select.idempotent` заменяют старые формы `Need`/`Read`.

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
разбудили шаг: trigger плюс гейтящие `Select`-входы. `Select.data_only()` —
окружающий контекст, а не причина, поэтому автоматически не линкуется; добавьте
явный `link`/`Relate` (или `Emit(links=...)`), если это настоящее evidence. Шаг,
у которого *все* входы read-only (fan-in/compose, разбуженный отдельным
`Consume`), линкует все разрешённые входы.

## `Need`, `Read`, `NeedSpec` и `ReadSpec` удалены

`reactifact/need.py`, `reactifact/read.py` и `reactifact/step/need.py` удалены.
Импортируйте `Select`/`SelectSpec`:

```python
from reactifact.step import Select, SelectSpec, Step, step
```

`Select.describe()` возвращает `SelectSpec` для контрактов и UI.

## `Consume` — единственный контракт пробуждения

`Consume` на agent'е решает, когда стартует группа. Он сохраняет
`Consume.by_field`/`by_status`, lifecycle-формы, `IdempotentConsume`,
`JoinConsume` и `AbsentConsume`. `Consume(..., wakes=False)` — legacy escape
hatch: новый код просто не включает тип в `consumes` (или использует
`Select.data_only()` для входа шага).

`Select.data_only()` по-прежнему собирается во входы шага (просто не гейтит).
Если значение нужно только прочитать и не включать во входной набор,
используйте `Latest[T]`; явная форма истории — `Select.all().unscoped()`.

## Пакеты

`reactifact.step` экспортирует `Step`, `Select`, `SelectSpec` и `step`.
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
- `Pipeline`/`Application`/`RunConfig`, chat, HTTP, daemon и MCP-транспорты.
- `Pipeline.branch`, `Pipeline.stage` и `Application.chat`.
