> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Миграция на reactifact 0.35.0

0.34 был additive-релизом. **0.35 — breaking-очистка authoring API**:
`Step.on` и оставшиеся конструкторы `Pipeline.agent(...)` удалены,
`StepReaction` стал явной per-step реакцией внутри `Group`, а типизированные
параметры — это входы, а не второй wake-контракт.

Миграция в основном механическая. Проходите разделы по порядку;
`CHANGELOG.md` — полный список изменений.

## Один pipeline — одна scheduling-единица

`pipeline.on(trigger, step)` остаётся коротким путём для одного шага. Он сам
создаёт группу; `Group` вручную нужен только для нескольких шагов.

```python
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")
```

## `Step.on` → `StepReaction` / `pipeline.on`

`Step.on=` удалён. Для одного шага перенесите trigger в `pipeline.on`:

```python
# было: Step.on из 0.33
answer = Answerer(on=Question)

# стало
pipeline.on(Question, Answerer(), name="answer")
```

Если несколько шагов в одной группе реагируют на разные артефакты —
используйте `StepReaction`:

```python
from reactifact._step import Select
from reactifact._group import Group, StepReaction

start = Group(
    steps=[
        StepReaction(ClassifyTurn(), on=Question),
        StepReaction(
            FastPathAnswer(),
            on=Select[TurnIntent].when(is_fast_path),
        ),
    ],
    name="start",
)
pipeline.mount(start)
```

`group.step(step, on=...)` собирает то же пошагово. Wake-контракт группы —
объединение реакций, если `Group.on=` не задан.

Внутри реакции типизированные параметры становятся **reads**: реакция заменяет
неявный readiness/event gate шага. Отсутствующий обязательный read — это
`MissingInputError`, а не тихий skip. `input_specs()` теперь показывает такие
входы как `read_only=True` с `gate_source="reaction"`.

## `Pipeline.agent/.group/.step` → `Pipeline.on`

Старые fluent-конструкторы удалены:

```python
# было
pipeline.agent(answer, consumes=[Question])
pipeline.agent([scout, verify], consumes=[Document])

# стало
pipeline.on(Question, answer, name="answer")
pipeline.on(Document, Group(steps=[scout, verify], name="inspect"))
```

`Group(steps=[...], on=...)` — явная многошаговая форма; `pipeline.mount`
добавляет группу, у которой уже есть wake-контракт.

## `Group(consumes=...)` → `Group(on=...)`

Ключ конструктора переименован:

```python
Group(steps=[answer], on=Question)       # канон
Group(steps=[answer], consumes=[...])    # TypeError с migration-подсказкой
```

В новом коде читайте wake-контракт через `group.on`. `group.consumes` остаётся
compatibility-атрибутом для существующих интеграций.

## `mount` vs `on`

Это взаимодополняющие API:

| Что есть | Что использовать |
| --- | --- |
| один шаг и trigger | `pipeline.on(trigger, step)` |
| группа без `on=` | `pipeline.on(trigger, group)` |
| готовая группа с `on=` | `pipeline.mount(group)` |
| фрагмент или последовательность | `pipeline.mount(...)` |
| staged-пайплайн | `mount`/`on` внутри нужной `stage` |

`Pipeline.on` — точечная сборка, а не замена `mount`.

## `Select.when` получает `Artifact`, а не `data`

Предикат следует новому контракту, как `Condition`, `Consume.condition` и
`StepInvocation`:

```python
# было: предикат получал модель
def is_fast_path(intent: TurnIntent) -> bool:
    return intent.route == "fast"

# стало: предикат получает typed artifact wrapper
from reactifact import Artifact

def is_fast_path(intent: Artifact[TurnIntent]) -> bool:
    return intent.data.route == "fast"
```

То же касается `Condition.equals`/`where` и typed `Select.when`. Это изменение
чаще всего переживает миграцию как неочевидный `AttributeError` на `.data`.

## `validate_contracts(groups=...)`

Канонический keyword теперь `groups=`, как `Pipeline.groups` и
`Runtime(groups=...)`. `agents=` остаётся compatibility-алиасом; передавать оба
нельзя:

```python
validate_contracts(groups=pipeline.groups, seeds=[Question], terminal=[Answer])
```

`Pipeline.validate()` и `Chat.describe()` внутри используют тот же путь.

## Cycle warnings в быстрых локальных проверках

Реактивный граф может легально содержать циклы, если runtime ограничивает их
`Budget`. `pipeline.validate()` предупреждает о `cycle`, пока не видит бюджет
или явное объявление:

```python
pipeline.validate(budget=Budget(max_seconds=60))       # production-форма
pipeline.validate(allow_cycles=[TurnIntent, FinalResponse])
pipeline.validate(allow_cycles=True)                   # быстрая локальная проверка
```

`allow_cycles=True` — только для быстрой проверки. В CI передавайте реальный
`budget=` или объявляйте ожидаемые типы цикла. Cycle detection строится по
step-level рёбрам, поэтому группа, которая производит артефакт и имеет другой
шаг, реагирующий на него, не считается self-циклом. Отдельный `self_wake`
warning ловит оставшийся случай: explicit `Group(on=T)`, который может
произвести `T` из ungated step. Добавьте `Guard`/`Ensure` или уберите trigger;
`allow_cycles=[T]` тоже подавляет его.

## Compatibility-имена

Остаются, но не являются дефолтом нового кода:

- `Agent` — compatibility-алиас `Group`;
- `pipeline_agents` — compatibility-алиас `pipeline_groups`;
- `wakes=` — advanced/internal wake-предикат, не authoring-контракт;
- `group.consumes` — compatibility-чтение wake-контракта; предпочитайте `group.on`.

## Что уже было additive в 0.34

0.34 добавил `Select.by_fields`, `Select[T].idempotent`, типизированный
`TurnContext`, публичные resource-factory типы и workspace-scoped
applications/traces. Миграция для них не нужна; руководство выше покрывает
только authoring-очистку 0.35.

## Куда дальше

- [Providers](providers.md) — `LLMSpec`/`EmbeddingSpec` и lifetime ресурсов.
- [Visualization & CLI](viz.md) — `wiring()`, contracts snapshots, `--wiring`.
- [API reference](api.md) — `Group`, `StepReaction`, `Select`, `Pipeline`.
