> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Миграция на reactifact 0.40.0

0.40 — релиз консолидации API: одно каноническое имя на концепцию и никаких
compatibility-алиасов. Всё остальное работает как в 0.39; ниже полный чек-лист
удалённых имён.

## 1. `Agent` → `Group`

`Group` — единица авторинга и планирования. Compatibility-имена удалены:

| Удалено | Замена |
| --- | --- |
| `from reactifact import Agent` | `from reactifact import Group` (или `from reactifact._group import Group`) |
| `ToolUseAgent` | `ToolUseGroup` |
| `HITLToolAgent` | `HITLToolGroup` |
| пакет `reactifact.agent` | `reactifact._group` |
| `normalize_agents(...)` | `normalize_groups(...)` |
| `group.agents()` | `group.as_units()` |
| `pipeline.agents` / `application.agents` / `runtime.agents` | `.groups` |
| `pipeline_agents(...)` hook фрагмента | `pipeline_groups(...)` |
| `Stage(... agents=...)` / `stage.agents` | `Stage(... groups=...)` / `stage.groups` |

```python
# было (0.39)
from reactifact import Agent
flow = Agent("echo", steps=[Echo()], on=[Consume(Question)])
pipeline.on(Question, ToolUseAgent(system="...", tools=[]))

# стало (0.40)
from reactifact._group import Group
flow = Group("echo", steps=[Echo()], on=[Consume(Question)])
pipeline.on(Question, ToolUseGroup(system="...", tools=[]))
```

## 2. Проводка: `Pipeline.add` удалён

`Pipeline.on(...)` создаёт соединённую единицу; `Pipeline.mount(...)`
подключает уже собранные группы и возвращает список подключённых групп. Он
больше не работает как fluent-`add(...)`:

```python
# было
pipeline = Pipeline(seed_type=Question, answer_type=Answer).add([answer])
```

```python
# стало
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount([answer])
```

Если `pipeline.add(group)` использовался для цепочки, сначала присвойте
pipeline переменной, затем вызовите `pipeline.mount(...)` отдельной строкой.

## 3. Ключевые слова Runtime и валидации

`groups=` — единственное написание. `agents=` удалён из `Runtime`,
`validate_contracts` и `normalize_groups`:

```python
# было
Runtime(context, agents=[group])
validate_contracts(agents=[group], seeds=[Question], terminal=[Answer])

# стало
Runtime(context, groups=[group])
validate_contracts(groups=[group], seeds=[Question], terminal=[Answer])
```

`Runtime(schedule=...)` тоже удалён; передавайте `turn_schedule=...`.
`Runtime.schedule` / `Application.schedule` / `Pipeline.schedule()` удалены;
читайте `turn_schedule`. `Pipeline.agents` и `Application.agents` удалены;
читайте `.groups`.

## 4. Keyed DI: `FromKey` удалён

Используйте `ResourceKey` прямо как metadata в `Annotated`:

```python
# было
from reactifact import FromKey
Primary = Annotated[str, FromKey(PRIMARY)]

# стало
Primary = Annotated[str, PRIMARY]
```

Отсутствующий обязательный ключ по-прежнему даёт `LookupError`, `T | None`
возвращает `None`. `Injected[T]` / `Inject()` / FastAPI-style алиас
`Depends()` не менялись.

## 5. Удалённые deprecated-мосты

| Удалено | Замена |
| --- | --- |
| `Daemon.runner` | `Daemon.app` |
| `Step.read_specs()` | `Step.wake_specs()` |
| `Artifact.history` | `context.version_history(artifact.id)` |
| `Artifact.at(version)` | `context.artifact_version(artifact.id, version)` |
| `Artifact.diff(...)` / `Artifact.get_all_versions()` | сравните записи `context.artifact_version(...)` сами |
| `Pipeline.add(...)` | `pipeline.mount(...)` |
| fallback фрагмента `pipeline_agents(...)` | `pipeline_groups(...)` |
| `normalize_groups(..., agents=...)` | `groups=` и `.as_units()` |

`Artifact` теперь чисто frozen-handle; все запросы версий идут через
владеющий `Context`.

## 6. Что остаётся

- Публичные `Consume` / `IdempotentConsume` остаются advanced runtime-specs;
  импорт из `reactifact.consume` не менялся.
- `Depends()` остаётся документированным FastAPI-style алиасом для `Inject()`;
  `Injected[T]` — предпочтительный shorthand.
- `run_subflow(..., agents=...)`, `swarm(..., agents=...)` и аргументы
  MCP/A2A-роутеров сохраняют имена: эти параметры принимают mapping или
  последовательность единиц, а не алиас `Pipeline`.
- Актуальный гайд — `docs/en/migration-0.40.md`; старые гайды остаются в
  репозитории как история.
