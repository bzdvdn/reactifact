# Контракт шага и effects (§24)

Один абзац, который стоит держать в голове, читая пример или пиша шаг:

> **Шаг описывает, что должно измениться, через effects — или возвращает свой
> результат; рантайм компилирует набор изменений в один атомарный патч и
> коммитит его. `Patch` почти никогда не собирают вручную — это транспорт
> рантайма.**

```python
from reactifact import Artifact, Effects
from reactifact.interaction import Ask

async def run(
    self,
    doc: Artifact[Document],
    turn: Artifact[Turn],
    effects: Effects,
) -> Ask:
    evidence = effects.create(Evidence(...), id="evidence:q1")
    answer = effects.create(Answer(...), id="answer:q1")
    evidence.link("extracted_from", doc)
    answer.link("supported_by", evidence)
    effects.update(turn, status="answered")
    return Ask("Утвердить смету?", kind="approval")   # HITL (§60)
```

Класс-шаг, который пишет эффекты, объявляет `effects: Effects` в `run()` —
рантайм инжектит слот, привязанный к запуску. Функция `@step` получает один
аргумент `StepInvocation` (по соглашению `inv`) и пишет через `inv.effects`; это один и тот же
набор эффектов, просто разные поверхности (у функции нет `self`).

`pipeline.on(Model, step)` будит шаг; его типизированные входы — reads.
`Annotated[T, Select...]` остаётся только для выбора, какой артефакт видит
параметр. Для не-гейтящего входа используйте явный `pipeline.on(trigger, step)`. Для `debounce`,
кастомных `event_types` и `include_subclasses` используйте явный
`Consume(...)` на agent'е.

`scope` коррелирует типизированные входы. `scope = "query_id"` — shorthand;
если коррелируемый артефакт опознаётся по *id*, а не по полю данных, укажите
владельца:

```python
scope = Scope("question_id", owner=Question)
```

Теперь `Question` матчится по `artifact.id`, а `Hypothesis`/`Evidence`/`Claim` —
по `data.question_id`. `Scope(..., key=fn)` задаёт кастомный extractor, когда
ключ лежит в `notes` (например, у `PendingQuestion`).

## Возврат или effects

Возврат модели (или списка моделей) — это create-сахар:

```python
async def run(self, question: Artifact[Question]) -> Answer:
    return Answer(text=question.data.text)
```

Для явного id/провенанса возвращайте `Emit`; для идемпотентного создания —
`Ensure`:

```python
from reactifact._step import Emit, Ensure

return Emit(
    Answer(text=...),
    id=f"answer:{question.id}",
    links=(("supported_by", evidence),),
)
return Ensure(Answer(text=...), source=question, prefix="answer")
# или: Ensure(Answer(text=...), id=f"answer:{question.id}")
```

`Emit` с существующим id обновляет артефакт (`upsert`). `Ensure` ничего не
делает, если артефакт уже есть, и применяет links только при создании; он
повторяет `create_once` / `create_once_from`. `None` означает «изменений нет»
(guard или неподходящая ветка).

Для мутаций возвращайте `Edit`, `Drop` или `Relate`, а не вызывайте effects:

```python
from reactifact._step import Drop, Edit, Relate

return Edit(ticket, status="closed")          # effects.update
return Drop(ticket)                            # effects.delete
return Relate(answer, "supported_by", evidence)
```

Используйте `effects` для batch/условных записей или когда id вычисляется в
runtime. `None` означает «изменений нет».

## Идемпотентность: `create_once` и `upsert`

Пересобираемому id (`f"answer:{qid}"`) нужен гард — `create_once` сворачивает
его в вызов:

```python
handle = effects.create_once(Answer(...), id=f"answer:{qid}")
if handle is None:
    return None  # уже отвечено — делать нечего
```

`Create` на существующий id и так работает как create-or-refresh (новая версия
той же логической сущности, §42/§43); `upsert` — явное имя для этого:

```python
effects.upsert(Summary(...), id=f"summary:{doc_id}")
```

## Ask, Act и Resume — инструкции

`Effects` — поверхность записи данных. `Ask`, `Act` и `Resume` — return-style
инструкции из `reactifact.interaction`:

- `Ask(...)` — HITL, создаёт `PendingQuestion`;
- `Act(...)` — намерение внешнего side effect, создаёт `PendingAction`;
- `Resume(question, answer)` — записывает ответ в существующий вопрос.

```python
from reactifact.interaction import Act

@step
def notify(ticket: Ticket) -> Act:
    return Act("notify", key=f"notify:{ticket.id}", payload={"to": ticket.email})
```

`Act` создаёт `PendingAction` под стабильным id `action:{key}` (retry или
ветка, дошедшая до того же действия, не создаёт второе). Шаг **не** выполняет
I/O сам: передайте `Runtime(dispatcher=...)`, и runtime вызовет его один раз на
закоммиченное намерение, записав `dispatched`/`failed`. Вызывайте `.apply()`,
когда шагу нужен `Handle` до коммита. См.
[patterns — Outbox](patterns.md#outbox-side-effects) и [durability](durability.md).

## Progress — не данные и не эффект

`progress: Progress` — третий инжектируемый коллаборатор, эфемерный
UI-сигнал:

```python
@step
async def answer(question: Question, progress: Progress, llm: LLMProvider | None) -> Answer:
    progress("Считаю…", count=3)
    ...
```

Это тонкая обёртка над `Context.announce`: `ProgressEvent` публикуется сразу
и никогда не попадает в коммит. Шагу, который только объявляет статус и
дальше вызывает LLM или инструменты, `Context` вообще не нужен. Если статус
должен пережить replay или попасть в «квитанцию» запуска — моделируйте его
status-артефактом (`recipes.status.StatusMachine`).

## Три слоя

| Слой | Что это | Кто пишет |
| --- | --- | --- |
| **Step** | реакция: guard → LLM/расчёт → `effects.*` или возврат | приложение (вы) |
| **Effects** | заявленный набор изменений (creates/updates/links/questions) на запуск | вы, через инжектированный `effects` |
| **Patch** | *скомпилированные* операции, применяемые одним коммитом | рантайм |

Шаг только с побочными эффектами объявляет `produces = ()` (или
`@step(produces=())`) и опционально `deletes = (T,)`; контракты тогда показывают
отсутствие creates и реальные цели удаления. Удаление всё равно идёт через
`effects.delete`/`Drop`.

Ничего не применяется, пока шаг не завершится — **атомарность структурная**
(§41), без rollback-машинерии. События, валидация по `produces` и трейс
чтений/записей выводятся из тех же скомпилированных операций.

## Зачем effects инжектятся

Слот эффектов привязан к запуску: рантайм кладёт новый перед вызовом и убирает
после (contextvar) — безопасно при параллельных шагах. Класс-шаг получает его
параметром (`effects: Effects`), функция — через `inv.effects`. Хэндлы можно
строить между выражениями (`evidence` создан выше и связывается ниже), поэтому
код читается «про артефакты», а не «про id».

## Где ещё встречается `Patch`

- **Свой `Step`, возвращающий `Patch`** — escape hatch для change-set,
  который нельзя выразить типизированными входами и эффектами.
- **Рецепты** (`fan_out_sources`, `materialize_doc`) пишут в слот;
  return-style шаги вроде `StatusMachine` возвращают `Edit`. Tool loop
  (`ToolUse`/`ToolUseHITL`) и HITL (`Ask`) — это взаимодействие, а не
  прямая запись данных.
- **Тесты и продвинутая сборка** могут строить `Patch`; обычным шагам он не
  нужен.

## Правило

```text
guard → decide → describe (effects) → return None
```

Если внутри шага появляется `Patch()` — остановитесь и пишите effects; компиляцию
делает рантайм.

## Функциональная форма (`@step`) — та же поверхность

Декорированная функция получает `call` и использует `inv.effects`:

```python
from reactifact._step import StepInvocation, step

@step(produces=Answer)
async def answer_turn(inv: StepInvocation) -> None:
    question = inv.trigger
    answer = inv.effects.create(
        Answer(text=...), id=f"answer:{question.id}"
    )
    answer.link("derived_from", question)
```

Возврат модели / списка / `Patch` / `None` компилируется рантаймом, поэтому
короткие шаги остаются однострочниками.

## Провенанс — это запрос

Ручные `link` — явная форма. Два сокращения упрощают обычный случай, не пряча
рёбра:

```python
from reactifact import CALCULATED_FROM

@step(provenance=CALCULATED_FROM)
def compute_variance(spend: Spend) -> Variance:
    return Variance(actual=spend.total)
```

`provenance=` связывает каждый артефакт, который шаг **реально разрешил**
(а не весь рабочий набор `consumes`), с каждым созданным артефактом. Имена
импортируйте из `reactifact` (`DERIVED_FROM`, `SUPPORTED_BY`, `CALCULATED_FROM`,
…), а не пишите строками; шаг, у которого `produces` выведен из аннотации
возврата, получает `DERIVED_FROM` по умолчанию. Явный `link` между той же
парой побеждает, так что сокращение не перетирает осознанный провенанс.

Чтение провенанса — тоже запрос:

```python
context.sources(answer)            # ['transactions.csv', 'budget.csv', 'policy.md']
for link in context.why(answer):   # обход в ширину по исходящим рёбрам
    print("  " * link.depth, link.relation, type(link.artifact.data).__name__)
```

`why()` идёт по рёбрам `supported_by` / `calculated_from` / … в ширину;
`relations=(...)` ограничивает обход, `max_depth=` его останавливает.
`SUPPORTED_BY` — только для
ответов/утверждений; вычисления — `CALCULATED_FROM` или `DERIVED_FROM`.

## Какой стиль выбрать

Подкласс и функция `@step` — два канонических стиля: подкласс, когда у шага
есть логика, достойная имени, `@step` — для короткой разовой операции.
Возврат `Patch` из своего `Step.run` остаётся низкоуровневым escape hatch,
а не повседневным стилем.
