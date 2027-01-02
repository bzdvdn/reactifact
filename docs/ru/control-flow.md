# Управление потоком: аналоги `Command`, `Send`, маршруты и циклы

В Reactifact нет императивного `Command(goto="node")` или
`Send("node", payload)`. Это осознанно: следующая нода выбирается не по
строковому имени — она просыпается, потому что появился или изменился
**типизированный артефакт**, который она потребляет. Паттерны ниже покрывают те
же задачи, что control flow в LangGraph, без ручных таблиц рёбер.

| LangGraph | Reactifact |
| --- | --- |
| `Command(goto="node")` | вернуть union-артефакт + `node.case(Model)`, фильтр порта `.where(...)` или `add_router(...)` |
| `Command(update={...})` | вернуть `Artifact` / `Updated` / `Deleted` / `Linked` |
| `Send("node", payload)` | `flow.fanout(...)` для статических ветвей; `list[Artifact[T]]` для динамической пачки; `map_reduce(...)` для map/reduce |
| `interrupt(...)` | `Human[T]` / `PendingQuestion` (resume через `ctx.resume` или `Chat.respond`) |
| возврат в раннюю фазу / `goto` назад | `flow.stage(..., reopen=True)` + feedback-артефакт, либо `Flow(..., allow_cycles=[T])` + `.changed`-порт |
| checkpointer | `Context`, sessions/checkpoints, `replay` |
| subgraph | `run_subflow(...)` или вложенный `Flow` в большем графе |

## 1. Условная маршрутизация вместо `Command(goto=...)`

Верните **union** из ноды-маршрутизатора. Каждая нода ниже подписывается на
один вариант через `node.case(Model)`; её разбудит только созданный вариант.

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class FastAnswer(BaseModel):
    text: str


class NeedRetrieval(BaseModel):
    query: str


def route(question: Question) -> FastAnswer | NeedRetrieval:
    if question.text.startswith("hello"):
        return FastAnswer(text="Hello!")
    return NeedRetrieval(query=question.text)


def answer_fast(item: FastAnswer) -> FastAnswer:
    return item


def retrieve(item: NeedRetrieval) -> NeedRetrieval:
    return item


flow = Flow("router")
question = flow.input(Question)
routed = flow.node(route, inputs={"question": question}, name="route")
flow.output(
    flow.node(answer_fast, inputs={"item": routed.case(FastAnswer)}, name="fast")
)
flow.output(
    flow.node(retrieve, inputs={"item": routed.case(NeedRetrieval)}, name="retrieve")
)
```

Если решение — поле уже существующего артефакта, фильтруйте порт, а не создавайте
новый тип:

```python
# downstream:
#   final = flow.node(finalize, inputs={"d": decision.where(lambda d: d.action == "final")})
#   read  = flow.node(resolve,  inputs={"d": decision.where(lambda d: d.action == "read_sources")})
```

Для LLM/классификатора с детерминированным fallback есть рецепт
`add_router(flow, MyRouter(), source=request)`. Все ветки проверяются статически:
переименование или удаление ноды не сломает строковый target, а `flow.wiring()` /
`flow.describe()` показывают получившиеся маршруты.

## 2. Динамический fan-out вместо `Send`

### Статические ветви: `flow.fanout`

Когда число ветвей известно при сборке графа:

```python
check, metrics = flow.fanout(question, check_policy, measure)
```

`fanout` монтирует каждую ветвь от одного source и возвращает handles по порядку;
дальше их можно объединить через `flow.join(...)` или `flow.any_of(...)`.

### Динамическая пачка: нода возвращает `list[Artifact[T]]`

Когда один артефакт порождает **N** элементов, верните список артефактов со
стабильными id:

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow


class Question(BaseModel):
    text: str


class Item(BaseModel):
    text: str


class Collected(BaseModel):
    items: list[str]


def split(question: Question) -> list[Artifact[Item]]:
    return [
        Artifact(Item(text=f"{question.text}:{index}"), id=f"item:{index}")
        for index in range(3)
    ]


def collect(items: list[Artifact[Item]]) -> Collected:
    return Collected(items=[item.data.text for item in items])


flow = Flow("send-like")
question = flow.input(Question)
items = flow.node(split, inputs={"question": question}, name="split")
out = flow.node(
    collect,
    inputs={"items": items.created.changed.debounce()},
    name="collect",
)
flow.output(out)
```

- каждый `Item` — обычный артефакт; потребитель может читать один или все;
- `.debounce()` на порту-списке собирает все элементы одной генерации;
- используйте `.changed`, а не `.created`, если задачу можно обновить/повторить;
- стабильные id (`item:{key}`) позволяют ретраю обновлять ту же сущность, а не
  плодить дубликаты.

### `map_reduce` для независимых задач

Для пачки изолированных map-задач с одним reduce используйте рецепт:

```python
import asyncio
from reactifact import Context
from reactifact.recipes import map_reduce


async def main() -> None:
    context = Context()
    result = await map_reduce(
        context,
        ["alpha", "beta", "gamma"],
        map_fn=lambda payload, index: {"text": payload["value"].upper()},
        reduce_fn=lambda rows: {"joined": " | ".join(row["text"] for row in rows)},
        key="my-job",
        concurrency=3,
        on_error="collect",
    )
    print(result.reduced)


asyncio.run(main())
```

`map_reduce` создаёт стабильные `MapTask`, запускает worker-ноду на задачу,
будит reducer на debounced `list[MapResult]` и возвращает `MapReduced`.
`on_error="collect"` оставляет упавшие задачи как `MapResult(error=...)`; дефолт
`"fail_fast"` пробрасывает ошибку. Выполнение идёт в изолированном дочернем
`Context` — используйте `result.context` для провенанса или мержите результат
явно.

### `Send` в разные типы нод

Строкового target нет. Возвращайте разные **типы артефактов** для разных
направлений (`FastAnswer` vs `NeedRetrieval`) либо один тип `Subtask` с полем
`kind` и маршрутизируйте через `.where(lambda task: task.kind == ...)` /
`add_router(...)`.

## 3. Возврат в раннюю стадию / циклы

Стадии — упорядоченные фазы, но поздняя стадия может вернуться в раннюю, если
та объявлена с `reopen=True`. Триггер — **событие артефакта**, подходящее ноде
этой ранней стадии, а не `goto`.

```python
from pydantic import BaseModel
from reactifact import Artifact, Budget, Flow


class X(BaseModel):
    count: int = 0


class Y(BaseModel):
    count: int = 0


class Done(BaseModel):
    count: int = 0


def step_a(x: X) -> Y:
    return Y(count=x.count + 1)


def step_b(y: Y) -> Artifact[X] | Artifact[Done]:
    if y.count >= 3:
        return Artifact(Done(count=y.count), id="done:1")
    # тот же id -> новая версия X -> updated event -> reopen стадии "a"
    return Artifact(X(count=y.count), id="x:1")


flow = Flow("review-loop", allow_cycles=[X])
x = flow.input(X).changed
with flow.stage("a", reopen=True) as stage_a:
    y = stage_a.node(step_a, inputs={"x": x}, name="a", provenance=None)
with flow.stage("b") as stage_b:
    out = stage_b.node(step_b, inputs={"y": y}, name="b", provenance=None)
flow.output(out.case(Done))

result = flow.run(
    Artifact(X(count=0), id="x:1"),
    budget=Budget(max_runs=20),
)
done = result.latest(Done)
assert done is not None
print(done.data.count)  # 3
```

Что делает runtime:

1. стадия `a` выполняется до quiescence: `X` -> `Y`;
2. стадия `b` выполняется: `Y` -> `X` (updated) или `Done`;
3. после завершения стадии `run_stages` проверяет, есть ли у **ранней** стадии с
   `reopen=True` подходящие pending-события; у `a` есть — планировщик
   возвращается в неё;
4. когда `step_b` возвращает `Done`, событий для стадии `a` больше нет, и run
   завершается.

Правила и подводные камни:

- `reopen=True` ставьте на **ранней** стадии, в которую хотите вернуться;
- feedback-артефакт должен подходить под входной порт этой стадии — обычно
  `.changed` (`created` + `updated`) или `.updated`; обновляйте тот же id, чтобы
  получить `updated`-событие;
- ограничивайте цикл `Budget(max_runs=...)` / `max_iterations` и/или предикатом
  порта `.where(...)`; структурной гарантии завершения нет;
- `allow_cycles=[T]` документирует ожидаемый цикл артефакта; в trace остаются
  решения `stage_enter` / `stage_settled` с `reopen=true`;
- если поздняя стадия производит событие для ранней стадии без `reopen=True`,
  валидатор предупредит; поставьте `reopen=True` или обработайте событие в
  поздней стадии.

Для generate → critique → rewrite лучше взять готовый рецепт:

```python
from reactifact import Flow
from reactifact.recipes import ReflectionLoop, add_reflection_loop

# MyLoop наследует ReflectionLoop и реализует draft/critique/rewrite/finish;
# max_rounds и accept_at задают границы цикла.
flow = Flow("reflection")
topic = flow.input(Topic)
final = add_reflection_loop(flow, MyLoop(), source=topic)
```

## 4. HITL, checkpoints и subflows

| Задача | Используйте |
| --- | --- |
| пауза для человека и resume | вернуть `Human[AnswerModel]` / `PendingQuestion`; resume через `ctx.resume(...)` или `Chat.respond(...)` |
| interrupt с типизированной формой | `Human[Model]` выставляет `resolution_schema`; невалидный ответ отклоняется до resume |
| checkpoint / replay / fork | коммиты/чекпоинты `Context`, `SessionStore`, `replay`, `context.branch()` / `merge()` |
| изолированный дочерний run | `run_subflow(...)` с trace/provenance-ссылками родителя; или отдельный `Flow`, встроенный в вызывающий граф |
| возврат в стадию | `flow.stage(..., reopen=True)` + feedback-артефакт (выше) |

## 5. Переход с LangGraph: чек-лист

1. Замените поля общего `State`/`TypedDict` на типизированные Pydantic-артефакты;
   производным артефактам давайте стабильные id.
2. Замените `add_edge` / `add_conditional_edges` на типизированные входы
   (`inputs={"artifact": port}`), `node.case(Model)` и `.where(...)`.
3. Замените `Command(goto=...)` на union-возврат; `Command(update=...)` — на
   возврат `Artifact` / `Updated` / `Linked`.
4. Замените `Send(...)` на `flow.fanout(...)` (статически), возврат
   `list[Artifact[T]]` (динамическая пачка) или `map_reduce(...)`.
5. Замените interrupt/checkpointer на `Human` / `PendingQuestion` + `Context`/
   `Chat`; циклы ограничивайте `Budget`.
6. Запустите `flow.validate()` и посмотрите `flow.wiring()` / `flow.describe()` /
   `flow.mermaid()` до run: неизвестные producers/consumers падают статически.
