> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Переход на reactifact 0.30.0

0.30 закрывает авторский API 0.x. Итоговое разделение:

- **authoring** — `Step` объявляет чтение и producción; `Agent` — чистая работа
  и policy; `Binding` несёт `Consume`-проводку;
- **definition** — `Pipeline` владеет проводкой, seed/answer-моделями и
  branch'ами;
- **execution** — `Application(pipeline)` валидирует и замораживает определение,
  затем запускает его с `RunConfig`; `Runtime` остаётся низкоуровневым движком хода.

Ниже — механические переименования и однострочные переписывания.

## `Step` владеет reads, `Agent` — чистая работа

Шаг больше не решает, когда запускаться. Он объявляет типизированные входы;
binding объявляет, что его будит.

Было:

```python
@step(consumes=[Consume(Question)], produces=Route, reads=Question)
async def classify(call: StepCall) -> None:
    ...
```

Стало — one-function agent:

```python
@agent
async def classify(question: Question) -> Route:
    return Route(kind="billing" if "invoice" in question.text else "general")
```

Стало — общий шаг внутри многошагового агента:

```python
@step(select=Question, produces=Route)
async def classify(question: Question) -> Route:
    ...


pipeline = Pipeline(seed_type=Question, answer_type=Route)
pipeline.bind(
    Agent("intake", steps=[classify, reply]),
    consumes=[Consume(Question)],
    name="intake",
)
```

У `Agent` больше нет `consumes`. Он есть у `Binding`:

```python
binding = Binding(agent, consumes=[Consume(Question)])
```

`Pipeline.bind` / `Pipeline.mount` создают bindings сами.

## `Pipeline` — authoring-объект и определение

`Pipeline.__init__` принимает статический контракт (не runtime-настройки):

```python
pipeline = Pipeline(
    name="qa",
    seed_type=Question,          # primary-вход (Chat/HTTP/tool)
    seed_field="text",
    answer_type=Answer,          # primary-выход
    # extra_seed_types=[...],    # дополнительные входы для валидации
    # extra_terminal_types=[...],# дополнительные допустимые финалы
    # allow_cycles=[...],        # ожидаемые циклы
)
```

Проводка — методами:

```python
pipeline.bind(agent, consumes=Question)
pipeline.mount(other_agent)              # сырой агент, wake от его steps
pipeline.mount(fragment)                 # PipelineFragment
pipeline.add(Binding(...))                # fluent mount
pipeline.branch(on=Route, key=..., cases={...})

with pipeline.stage("collect"):
    pipeline.mount(collector)
```

- `pipeline.agents` — чистый список `Agent`;
- `pipeline.bindings` — проводка (`Binding`);
- `pipeline.branches` — условные routing-группы и их возможные outputs;
- `pipeline.stages` — объявленные стадии;
- `pipeline.seed_types` / `pipeline.terminal_types` — объединённые наборы
  primary + extra.

### `StepGroup` становится `Agent` + `Binding`

`StepGroup`, `create_step_group` и `groups=` удалены. `StepGroup` был сразу и
wake-контрактом, и единицей работы; разделите его явно:

| Было | Стало |
| --- | --- |
| `StepGroup(...)` / `create_step_group(...)` | `Agent(...)` + `Binding(...)` |
| `groups=[...]` в `Pipeline`/`Runtime`/`Chat` | `Pipeline.bind`/`mount` (или `Runtime(bindings=...)`) |
| `StepGroup.consumes` | `Binding(..., consumes=...)` |
| `StepGroup.produces` (алиас steps) | `Agent(steps=[...])` |

`Stage` (новое в 0.30) — immutable-значение из `pipeline.stages` и staged
schedule.

## Создание `Application`

`Pipeline` владеет определением; настройки исполнения — в `RunConfig`.

```python
from reactifact import Application
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.bind(classify, consumes=Question)

app = Application(pipeline, config=RunConfig(traces=True))

app.pipeline is pipeline      # то же определение
app.validation                # ValidationReport из создания Application
app.run(seed)
app.chat()
app.http()
app.as_tool()
```

`Pipeline.compile()` удалён — в 0.25.1 его не было. Используйте
`Application(pipeline)`: конструктор выполняет валидацию и заморозку, которые
раньше были отдельным шагом compile.

Создание `Application` по умолчанию валидирует контракт, замораживает проводку
и возвращает app. `validate=False` — escape hatch для частичных/динамических
пайплайнов; `strict=True` валит и на warnings.

Провайдеры живут в `RuntimeResources`: используйте `RunConfig(resources=RuntimeResources(llm=...))` или фабрику `resources`, принимающую `ResourceContext`. `RunConfig.llm` удалён, а `app.daemon(seed_source=...)` — путь для планировщика.

`Pipeline.validate()`, `.describe()` и `.mermaid()` остаются на определении.
`Application` делегирует их в `.pipeline`.

Тип приложения — `Application`.

## `RunConfig` и turn schedule

`RunConfig` владеет ресурсами, tracing, бюджетом, concurrency, lifespan и trace
sampling. У `Pipeline` больше нет runtime-настроек.

Стратегия хода выводится из определения:

- нет стадий → `ReactiveSchedule`;
- есть `pipeline.stage(...)` → `StagedSchedule`.

`Pipeline.turn_schedule` и `Application.turn_schedule` — read-only
properties. `RunConfig.turn_schedule` и аргумент `turn_schedule=` у `Application` удалены.
`Runtime(turn_schedule=...)` остаётся низкоуровневым override.

## `Runtime` — низкоуровневый

`Runtime` больше не экспортируется из `reactifact`:

```python
from reactifact.runtime import Runtime

runtime = Runtime(context, pipeline=PIPELINE)   # выводит bindings
runtime = Runtime(context, bindings=[...])      # явные scheduling units
```

`Runtime(pipeline=...)` принимает `Pipeline`, не `Application`; если есть
app, передайте `app.pipeline`. `Runtime(agents=...)` остаётся shortcut для
сырых агентов.

## `Chat`

Открывайте чат из скомпилированного приложения; `Chat(pipeline=...)` принимает
и `Pipeline`, и `Application`:

```python
from reactifact import Application
app = Application(PIPELINE, ...)
chat = app.chat()              # canonical: app.pipeline + app.config + app.validation
```

`agents=`, `steps=`, `seed_type=`, `seed_field=` и `answer_type=` удалены:
ими владеет pipeline. `Chat` принимает `pipeline=...`, а
`quick.chat_agent(pipeline, ...)` следует тому же правилу. `ChatAssistant`
теперь внутренний `_ChatEngine` (не публичный).
Сырой `Pipeline` по умолчанию валидируется (`validate=False` отключает).
Типизированные ресурсы автоматически попадают в seeds, если
`RunConfig.resources` — конкретный `RuntimeResources`; для фабрики передайте
`resource_types=[...]`.
`Chat.describe(with_memory=True)` включает memory bindings чата;
`with_memory=False` — только pipeline/user проводку. `Chat` отдаёт `budget`,
`resources`, `turn_schedule`, `memory` и `memory_agents`.

## Branch — routing, не exclusivity

`Pipeline.branch` гейтит только событие `on` и не утверждает, что его case'ы —
единственные producers артефакта.

- `pipeline.branches` отдаёт `on`, `cases`, `default` и `outputs` по case'ам;
- несколько агентов могут производить один тип — это норма для реактивного
  графа;
- `ambiguous_producer` удалён из `validate_contracts`;
- неизвестный ключ branch без `default` пишет runtime-decision
  `branch_unmatched`.

## Прочие переименования

| Удалено | Замена |
| --- | --- |
| `@step(consumes=...)`, `Step.consumes` | `@step(select=...)` + `Binding(..., consumes=...)` |
| `Step.reacts_to` | `Read.on_create(...)`, `Read.on_update(...)`, `Read.on_stale(...)` |
| `Step.also_creates` | `produces=(Primary, Extra)` |
| `OnCreate` / `OnUpdate` / `OnDelete` / `OnStale` | `Consume.on_create` / `on_update` / `on_stale` / `on_delete` |
| `StepGroup`, `create_step_group`, `StepGroupSpan` | `Agent` |
| `groups=` в `Runtime`/`Pipeline`/`Chat`/`subflow`/`swarm` | `agents=` / `bindings=` |
| `Pipeline(routes=[...])` | `pipeline.branch(...)` |
| `Runtime(agents=[*route.agents(), ...])` | `Runtime(bindings=[...])` |
| `ContractReport.groups`, `GroupContract` | `ContractReport.agents`, `AgentContract` |
| `[tool.reactifact] groups` | `[tool.reactifact] agents` |
| `StepCall` | `StepInvocation` |
| `Read(T, required=False)` | `T | None`; read-only: `Consume(T, wakes=False)` |
| `Agent.produces` | `Agent(steps=...)` |
| `reactifact.commit.Read` | `CommitRead` |
| `ProduceRun` | `StepRun` |
| `RunTrace.group` | `RunTrace.agent` |
| `consume=` у `TurnContextStep` / `ScopedCleanup` | `read=` |
| `RuntimeResources(trace_truncate=...)` | `Tracer(limits=TraceLimits(max_data_chars=...))` |
| `"detail"` в HTTP error body | `error.message` |
| `MemoryStore.remember_from` | `remember_artifact` |
| `ReflectionLoop`/`PlanExecute` `.group()` / `.consumes()` | `.pipeline_bindings()` / `.pipeline()` / `.reads()` |
| модуль `reactifact._step` | `reactifact.agent.step` |

## Что остаётся

`StepInvocation` остаётся низкоуровневым escape hatch для императивных шагов и
ручной работы с effects. Для нового кода предпочитайте типизированные параметры
и return-аннотации.

`ScenarioLab`, `Chat`, subflows и рецепты сохраняют роли; там, где
runtime раньше принимал agents, теперь принимаются bindings.
