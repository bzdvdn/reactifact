# Концепции

Эта страница — актуальный рабочий обзор шести строительных блоков и их
взаимодействия. Исходное обоснование дизайна — в историческом
[constitution.md](../constitution.md) (эпоха 0.25, на английском); он полезен для
понимания замысла, но не для актуальных примеров API. Принятые решения собраны в
[Architecture decisions](../decisions/README.md).

## 1. Context

`Context` — версионируемое рабочее состояние. Как git, он хранит историю
коммитов, где каждый коммит — результат применения одного или нескольких
**патчей**.

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import FileSystemSource

ctx = Context(
    resources=RuntimeResources(
        sources={"docs": FileSystemSource("./docs")},
    )
)
```

Ключевые возможности:

| Возможность | Назначение |
| --- | --- |
| `create / update / delete` | кодирование намерения (в runtime запускается посредством агентов) |
| `list_artifacts(Model)` | запрос текущего состояния по типу артефакта |
| `view((M1, M2), condition=…)` | запрос по нескольким типам для решений и памяти чата |
| `related(artifact_id, relation)` | проход по графу провенанса |
| `announce(message, kind=…)` | событие прогресса/статуса для UI |
| `diff / checkout / merge` | просмотр или откат истории; слияние веток |

`Context.resources` несёт то, что *не является состоянием*: провайдеры (LLM,
эмбеддер), источники и произвольные ресурсы приложения (каталог цен, папка
изображений). Агенты их читают, но никогда не сохраняют.

## 2. Artifact

`Artifact` — неизменяемый handle `(id, version, data, content_hash, …)`, где
`data` — модель `pydantic`. Артефакты — **полноценные объекты**, а не строковые
блобы. Каждая ревизия живёт в `ArtifactStore` контекста; читать историю через
`Context.artifact_version`/`version_history`/`find_versions`. Мутация —
только `Context.update` (или effects), не изменение `artifact.data` на месте:
identity — это content hash.

```python
class Evidence(BaseModel):
    query_id: str
    source: str
    text: str
    score: float
```

Правила:

- У каждого артефакта стабильный `id`. Предпочитайте стабильные id случайным
  (`answer:{query_id}`, `ref:{stable_id}:{owner}`) — идемпотентность и связывание
  провенанса становятся тривиальными.
- `query_id` — соглашение об «owner-ключе», когда к одному ходу работы (вопросу,
  исследовательскому повороту) относится много артефактов. На нём построены
  рецепты и примеры.
- Артефакты иммутабельны как *данные*; изменения выражаются патчами, которые
  создают новые версии.

## 3. Effects и Patch

Обычная авторская поверхность — return-style инструкция: `Ensure`
(идемпотентное создание), `Emit` (upsert), `Edit`, `Drop` или `Relate`.
Рантайм компилирует инструкцию в один атомарный **`Patch`** — скомпилированный
транспорт.

```python
from reactifact._step import Ensure, step

@step
def answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(...), source=question)
```

Для пакета условных записей или когда нужен handle до коммита, инжектите
`effects: Effects` и используйте `create/update/delete/link/upsert` напрямую.
Класс-шаг объявляет `effects` в `run()`; функция `@step` тоже может его
принимать.

```python
from reactifact import Effects

async def run(self, effects: Effects) -> None:
    answer = effects.create(Answer(query_id=qid, text=text), id="answer:q1")
    answer.link("supported_by", evidence_id)
    effects.update(some_artifact, status="answered")
    return None
```

**Скомпилированные операции** (`reactifact.operations`):

| Операция | Смысл |
| --- | --- |
| `Create` | добавить артефакт (опционально со стабильным `id`) |
| `Update` / `update_fields` | новая ревизия артефакта |
| `Delete` | удалить артефакт |
| `Link` | соединить `source →rel→ target` (провенанс) |
| `Unlink` | убрать связь |

`Patch` (контейнер) собирает рантайм; эффекты
сочетаются *внутри* одного produce, поэтому ничего не применяется до компиляции
рантаймом — атомарность структурная (§41).

HITL — это `Ask(...)` → `PendingQuestion`, ответ через `Resume(...)` (см. [patterns](patterns.md)).

## 4. Group (единица планирования)

Модель — это шаги. **`Group`** — одна единица планирования: именованный
набор шагов, которые делят контракт пробуждения (`on`/`consumes`) и операционную
политику — retry, timeout, fallback, priority, лимит параллельности,
capabilities. Движок может обернуть отдельный шаг в неявную группу из одного шага,
поэтому в обычном случае контейнер не нужен; явный `Group` — это то, как
несколько шагов делят один коммит и одну политику. `pipeline.to_application()`
валидирует контракт и замораживает определение; `Runtime` остаётся
низкоуровневым движком одного хода, который используют адаптеры.

```python
from reactifact._group import Group
from reactifact._pipeline import Pipeline

pipeline = Pipeline(seed_type=UserMsg, name="repair")
pipeline.on(
    [UserMsg, Project],
    Group(steps=[collect, pick, plan, estimate, approval, assistant]),
    name="repair_flow",
)
RepairFlow = pipeline
```

- `steps` — экземпляры шагов. Типизированные входы питают шаг и не дают ему
  выполниться, пока нужных артефактов нет; `produces` — разрешённый набор
  Create-типов. Основной output идёт первым, дополнительные create-only типы —
  в том же tuple: `produces = (Primary, Extra)`; старое написание
  `also_creates=` удалено в 0.23, поэтому дополнительные типы указываются
  прямо в `produces`.
- `consumes` agent'а — единственный контракт пробуждения *группы*; аннотации
  шага сами по себе группу не будят. `pipeline.on(trigger, step)` называет
  события группы. Шаг без `StepReaction` сохраняет reactive-дефолт: его
  обязательные типизированные входы сужают событие и держат шаг, пока входы не
  появятся. `StepReaction` делает триггер одного шага явным (тогда его
  типизированные параметры — чистые reads). Остальные
  типизированные параметры — reads. `IdempotentConsume(T, id_of=...)` будит
  только пока производного id нет. `debounce=True` схлопывает несколько
  событий одного поколения в один запуск; `Select[Base].subclasses()` будит и на
  наследниках. `JoinConsume`/`AbsentConsume` коррелируют типы — см.
  [patterns](patterns.md).
- Шаги внутри одной группы могут реагировать на разные артефакты.
  `StepReaction(step, on=...)` (или `group.step(step, on=...)`) сужает один
  шаг, ничего не добавляя самому шагу: группа просыпается на объединение, а
  каждый шаг выполняется, только когда событие подходит под его `on=`.
  Реакция заменяет неявный gate шага по типизированным входам, поэтому его
  типизированные параметры становятся чистыми reads. `StepReaction` — это
  обёртка wake-контракта, а не подкласс `Step`: сам шаг остаётся чистым и
  переиспользуемым. См. [patterns](patterns.md#one-group-several-reactions).
- Кастомная работа живёт в подклассе `Step`; `Group` только группирует шаги
  и несёт политику. `Patch` остаётся низкоуровневым транспортом, который
  runtime собирает из эффектов.
- Runtime будит agent'и по событиям, соблюдая бюджет и параллельность.

## 5. Step

`Step` — место, где происходит работа. Класс-шаг получает типизированные
входы плюс `effects: Effects` в `run()`; входы задаются аннотациями:

```python
from reactifact import Artifact, Effects, Progress
from reactifact._step import Step

class EstimateStage(Step):
    produces = (Project,)

    async def run(
        self,
        project_art: Artifact[Project],
        effects: Effects,
        progress: Progress,
    ) -> None:
        ...
        progress("Считаю смету…")
        effects.update(project_art, stage="estimate")
```

`progress` опционален: он публикует эфемерный UI-статус (`ProgressEvent`) и не
требует инжектить весь `Context`. Используйте его, когда шаг только объявляет
статус, а дальше работает с LLM, инструментами или доменной логикой. Тот же
резолвер инжектит и другие не-модельные параметры из `RuntimeResources`.
Обычная аннотация сервиса **обязательна** и при отсутствии регистрации даёт
`MissingResourceError`: `llm: LLMProvider` безопасен, если провайдер
гарантирован. `llm: LLMProvider | None` нужен только для offline/fallback-ветки
и возвращает `None`, а не падает. Явно зарегистрированный тип выигрывает у
артефакта, поэтому
pydantic-настройки (`resources.register(Settings, Settings(...))`) можно
инжектить как ресурс; незарегистрированные pydantic-модели остаются
артефактами. Keyed-значения (два инстанса одного типа, `list`, `Callable`,
скаляр) берите через `Annotated[T, KEY]`; см. [patterns](patterns.md).

Типизированная подпись шага — это его **набор входов**. `pipeline.on(trigger, step)`
объявляет, что будит шаг; все остальные типизированные параметры — reads:

```python
class PickStage(Step):
    async def run(
        self,
        user: Artifact[UserMsg],
        project: Artifact[Project],
    ) -> Any:
        ...
```

`user` — сработавший артефакт; `project` всё так же собирается, валидируется
и попадает в provenance, но не гейтит шаг. `on = UserMsg` — обычная форма;
`on = Select[UserMsg].on_create()` добавляет lifecycle, а
`on = Select[UserMsg].by_field(...)` — условие. `Annotated[T, Select...]`
остаётся только для выбора, *какой* артефакт видит параметр.
`Annotated[T, Latest()]` — разовый запрос к контексту, а не объявленный вход.
Для не-гейтящего входа используйте явный `pipeline.on(trigger, step)`; шаг без
реакции всё равно гейтится обязательными типизированными входами.
`StepReaction` заменяет этот гейт, когда шагу нужен собственный триггер.

`Group.on=` остаётся явным: это wake-контракт группы (`group.on` его отдаёт;
внутренняя runtime-форма — `group.consumes`). Если `pipeline.on(...)`
называет тип, который агент не потребляет, `pipeline.validate()` сообщает
`step_unreachable`; не полагайтесь на вывод wake-контракта из шага.

Приоритет гейтов, если объявлено несколько: `Group.on=` — внешний wake-контракт;
`StepReaction` заменяет неявный gate этого шага; `select=` — явный
низкоуровневый input/gate-контракт; `Annotated[T, Select...]` только выбирает,
*какой* артефакт читает параметр, и гейтом не является.

Условие сужает, какие артефакты подходят входу:
`Select.by_field`/`Select.by_status` для одного равенства,
`Select.by_fields({...})` для mapping полей, `Select.by_id(...)`/
`Select.by_key(...)` для одного точного id или дерево `Condition` внутри
`Select.where(...)` для составных проверок.
`Consume.by_field`/`by_status` используйте, когда условие должно также
управлять пробуждением. Рантайм фильтрует до вызова `run()`, а
`select.describe()` отдаёт условие контрактам и UI. Для per-parameter фильтров
без `Annotated` используйте `@step(selects={name: Select})` /
`Step(selects={...})`: неизвестные имена, коллабораторы, union нескольких типов
и несовпадение типа отклоняются при создании шага. См.
[patterns](patterns.md).

`T` инжектит модель данных, а `Artifact[T]` — handle (id, версия, для `Edit`/
связей). Добавляйте `| None` к любой форме, если вход может отсутствовать:
`Artifact[T] | None` даёт handle или `None`, а не модель данных.

Функциональная форма принимает те же типизированные параметры:

```python
@step
def answer(evidence: Evidence) -> Answer:
    return Answer(text=evidence.text)
```

Шаг, которому нужны id триггера, сырое событие, request хода или эффект-слот,
принимает один `inv: StepInvocation` — это низкоуровневая форма.

Возврат модели — create-сахар; `effects.*` — для update, link, HITL и
дополнительных create. Return-аннотация — это дефолтный `produces`;
`produces=` нужен только когда effects создают типы динамически (`-> None`)
или вывод невозможен (`-> Patch`, голый `Emit`/`Ensure`). `produces` валидирует каждый Create-тип, включая
созданные эффектами. См. [effects](effects.md) и [patterns](patterns.md).

Соглашение: **сначала детерминизм** (§67). Право на запуск решают
типизированные входы и `Select` шага, а не ручное ребро графа; LLM применяется только к
генеративным задачам и оборачивается схемой + фолбэком.

## 5.0 Проводка над шагами: `Pipeline`

`Step` содержит работу и типизированные нужды; `Group` добавляет контракт
пробуждения и политику. `Pipeline` объявляет, кто на какой артефакт реагирует;
`pipeline.to_application()` собирает runnable-приложение, а `app.pipeline` остаётся
тем же определением:

```python
from reactifact import Application
from reactifact._group import Group
pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
pipeline.on(Question, classify, name="classify")
pipeline.on(Route, answer, name="answer")
app = pipeline.to_application()
app.pipeline  # то же определение Pipeline
result = app.run(Question(text="..."))
```

Group — это `Consume` на событие артефакта, а не прямой вызов другого шага.
`pipeline.branch(on=TurnIntent, key=..., cases={...})` компилируется в
`Consume(on, condition=...)`; `Group` остаются переиспользуемыми.

Для упорядоченных барьеров используйте стадии; тогда у того же `Pipeline`
появляются `.stages` и staged-стратегия хода:

```python
with pipeline.stage("collect", wake="turn"):
    pipeline.on(Question, collect, name="collect")
with pipeline.stage("answer", wake="context"):
    pipeline.on(Evidence, answer, name="answer")
```

Смешивать нельзя: либо все agent'и внутри стадий, либо все плоские.

## 5.1 Условия запуска (guards)

`Guard` решает, запускать ли шаг; это не валидация входов. `pre` видит
`context`, `event` и `trigger` **до** разрешения типизированных входов, поэтому
может пропустить шаг, который иначе дал бы `MissingInputError`
(`Guard.idempotent`, `Guard.field`, `Guard.event`). `post` получает уже
собранный `StepInvocation` и может смотреть на `inputs` (`Guard.ready`,
`Guard.has`). Отказ записывает decision `skipped_guard` и шаг не выполняет.

```python
@step(guard=Guard.idempotent(AnswerKey))
def answer(question: Question) -> Ensure[Answer]:
    return Ensure(Answer(...), id=AnswerKey(question.query_id))
```

`ArtifactKey` даёт стабильной id имя, чтобы guard, запись и `Select.idempotent`
целились в один артефакт, а не собирали `f"answer:{id}"` в трёх местах.

## 5.2 Упорядоченные стадии

`Pipeline` по умолчанию реактивный: каждый агент запускается, когда совпадают
его `consumes`. Стадии объявляются через `pipeline.stage(...)`.
добавляет **барьеры квиесценции**: внутри стадии агенты остаются реактивными,
следующая стадия стартует только когда текущая успокоилась. Позднее событие
может вернуть в предыдущую стадию через `Stage(reopen=True)` в пределах бюджета
хода.

```python
pipeline = Pipeline(
    stages=[Stage("collect", [collector]), Stage("answer", [answerer])],
    seed_type=Question, answer_type=Answer,
)
```

Стратегия следует из определения: `StagedSchedule`, если у pipeline есть
стадии, иначе `ReactiveSchedule`. Агенты, не названные ни в одной стадии, выполняются в финальной стадии `extras` (покрытие — по
имени агента); сюда попадают Chat-owned memory-агенты. По умолчанию стадия
просыпается на артефактах, созданных ранее в этом же ходе; `Stage(wake="context")` дополнительно видит долгоживущие
артефакты контекста, а `Stage(wake="events")` полагается только на pending-события.
После завершённого staged-хода pending-события, которые никто не может
consume-ить, удаляются до финального save; `RunConfig(drain_unmatched_events=False)`
сохраняет их для отладки, а `RunConfig(post_turn=...)` вызывает sync/async
cleanup-хук после schedule и до save.

## 6. Провенанс

Каждый производный артефакт ссылается на то, что его произвело. Runtime
записывает **чтения и записи** автоматически; ваш код добавляет доменные связи
через `patch.link`:

```text
Answer ──supported_by──► Claim ──derived_from──► Evidence ──extracted_from──► Doc
```

Зачем это нужно:

- **Объяснимость** — «покажи источники» — это запрос по связям, а не память LLM.
- **Оценка** — сила ответа = соединение уверенности утверждений и поддержки
  доказательствами.
- **Детерминированный аудит** — каждый трейс содержит чтения/записи каждого
  спана агента.

## Сопутствующие куски

- **`Budget` / `RunOutcome` / `RunStats`** — лимиты на запуски, итерации, время,
  вызовы инструментов и токены/стоимость LLM; при исчерпании runtime
  останавливается и сообщает outcome (`RunStats` несёт тоталы токенов/стоимости;
  для стоимости нужен инжектированный `pricer`).
- **`Event` / `EventType`** — формат «что-то изменилось»; агентов будят события
  создания/обновления артефактов, а announce порождает `status`-события на пути
  к UI. `ARTIFACT_STALE` возникает автоматически, когда учтённая зависимость
  артефакта (§43-44) получает новую версию — подписка через `Consume.on_stale(Type)`
  (или явный `Consume(Type, event_types=[...])`).
- **`Trigger`** — вторичное условие входа для produce (периодический или таймерый
  запуск), независимое от потребляемых артефактов. `context_condition` —
  форма с двумя артефактами (нужна для join/корреляции); `debounce` — флаг,
  который читает `Runtime`, чтобы схлопнуть повторные события в один запуск.
- **`Session` / `SessionStore`** — долговременная рабочая память чата между
  запросами, поверх KV-чекпойнта (файл или SQLite); `Context.compact(...)`
  ограничивает историю долгоживущей сессии.

## Какой API использовать?

Это лестница, а не новые концепции: начинайте с первой строки и спускайтесь
ниже только когда задача действительно этого требует.

### Авторинг шага

| Что нужно | Что использовать | Заметка |
| --- | --- | --- |
| Одно типизированное преобразование | `@step` + a return annotation | верните модель или используйте `inv.effects` для update/link |
| Типизированные входы, несколько эффектов, HITL | класс `Step` с `run(..., effects: Effects)` | полная форма; см. [Effects](effects.md) |
| Ручная сборка операций | `Patch` / `Effects` в своём `Step` | escape hatch, не повседневный стиль |

### Планирование

| Что нужно | Что использовать |
| --- | --- |
| Реакция на тип | `Type` |
| Только одно lifecycle-событие | `Select[Type].on_create()`, `Select[Type].on_update()`, `Select[Type].after_delete()`, `Consume.on_stale(Type)` |
| Условный переход | `Consume.by_status(...)` / `Consume.by_field(...)`, `Annotated[T, Select.by_field(...)]` |
| Реакция шага / чтение без гейтинга / latest / scoped lookup | `pipeline.on(trigger, step)` (или `Select[T]...`), `Annotated[T, Latest()]`, `Scope(...)`, `scope=` у `Step`/`@step` |
| История между ходами | `Annotated[list[Artifact[T]], Select.all().unscoped()]` / `Annotated[T, Latest(), Unscoped()]` |
| Периодический/join/absent/debounced | `Trigger`, `JoinConsume`, `AbsentConsume`, `debounce=True` |

### Потоки

| Что нужно | Что использовать |
| --- | --- |
| Канонический чат-UI | `ChatEvent` из `Chat.stream()` / `create_chat_router` |
| Живой UI / Studio / token deltas | `RunEvent` из `Runtime.astream_events(stream_mode=...)` |
| Простой CLI/статус | `ProgressEvent` из `Runtime.astream()` (legacy status stream) |

### Persistence и память

| Что нужно | Что использовать |
| --- | --- |
| Продолжить разговор | `SessionStore` + `session_id` |
| Ограничить/суммаризовать prompt | `ChatMemory` (`WindowPruner` / `RollingDigestSummarizer`) |
| Помнить факты между сессиями | `MemoryStore` (`recipes`) |
| Посмотреть/отыграть ход | `ContextCheckpoint` (`context.checkpoints()` / `at()`) |
| Попробовать альтернативные пути | `context.branch()` + `merge()` |

### Владение ресурсами

`RuntimeResources.aclose()` закрывает `llm` и `embedder`, а также каждый
typed-ресурс, зарегистрированный с `owned=True` — в обратном порядке
регистрации, до провайдеров. Закрытие duck-typed: async `aclose()` или sync
`close()`.

```python
resources.register(
    ImageRenderSettings,
    ImageRenderSettings(provider=image_from_env(), out_dir=...),
    owned=True,
)
...
await resources.aclose()  # owned-ресурсы, затем embedder, затем llm
```

Всё остальное (`sources`, общие клиенты, `MemoryStore`, пулы БД) принадлежит
приложению: оставляйте `owned=False` (по умолчанию) и закрывайте в lifespan, а
не на каждый ход. У app-wide инстанса один владелец — `Application`:
`app.run()`, `app.chat()` и `app.daemon()` используют его совместно, а
`await app.aclose()` (или `async with app:`) закрывает его, если приложение
само его создало. Callable `RunConfig.resources` владеет каждым возвращённым
инстансом и закрывает его после scope — `Chat` делает это на каждый ход.
