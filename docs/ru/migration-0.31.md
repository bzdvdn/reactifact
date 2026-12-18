> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Переход на reactifact 0.31.0

0.31 — аддитивный релиз авторского слоя: приложения на 0.30 продолжают
работать без переписывания. Добавлены структурированная интроспекция `Read`,
декларативные условия, enum-ключи веток и несколько lifecycle/cleanup-хелперов.
Ни один публичный символ не удалён и не переименован.

## Интроспекция `Read` и условия

`Read.by_field`/`by_status` теперь возвращают декларативный `Condition`, а не
непрозрачную lambda. Фильтрация в рантайме не изменилась; выигрыш — условие
можно прочитать в контрактах и диагностике:

```python
from reactifact.selector import Condition, Read

active = Condition.all_of(
    Condition.not_equals("status", "draft"),
    Condition.equals("kind", "policy"),
)

read = Read.where(Doc, active)
read.describe().condition   # "(status != 'draft') and (kind == 'policy')"
```

`Read.describe()` возвращает `ReadSpec` (`artifact`, `kind`, `events`,
`read_only`, `condition`, `condition_data`). `StepContract.reads` в JSON-отчёте
контрактов отдаёт тот же набор входов; текст условия теперь
`status == 'ready'`, а не `<lambda>`.

Обычные callable и `Read.where(...)` продолжают работать. `Condition` нужен
для составной проверки; одно равенство по-прежнему лучше читается как
`Read.by_field(Doc, "kind", "policy")` или `Annotated[Doc, When(...)]`.

## Enum-ключи веток

`Pipeline.branch` принимает членов одного `Enum` в `cases`/`default`; label в
контрактах, JSON, HTML и Mermaid берётся из `.value`:

```python
from enum import StrEnum

class Kind(StrEnum):
    BILLING = "billing"
    TECHNICAL = "technical"

pipeline.branch(
    on=Route,
    key=lambda route: route.kind,
    cases={Kind.BILLING: billing, Kind.TECHNICAL: technical},
    default=Kind.BILLING,
)
```

`key` может вернуть член enum или его `.value`. `default="billing"`
нормализуется в `Kind.BILLING`. Не смешивайте строки и члены enum в одном
`cases`: `Pipeline.branch` явно отклонит такую смесь.

## Стабильные id `ToolAnswer` и события цикла

`ToolUse`/`ToolUseHITL` принимают `answer_id=` (`ArtifactKey[ToolAnswer]` или
строку) либо `answer_id_of(trigger, query_id)`. Передача обоих — `TypeError`.
Запись идёт через `create_once`, поэтому повторный прогон того же хода не
создаёт дубликат; сам цикл это не пропускает.

`on_event(name, payload)` у `ToolUse`/`NativeToolUse` отдаёт `round_start`,
`tool_call`, `tool_result` и `final` в обоих циклах. Native-прогресс
по-прежнему идёт через `Context.announce`; статус `@tool(progress=...)`
эмитится один раз.

## Дополнения `TurnContext`

`TurnContext` получает `query_id` и `previous_history`;
`TurnContextStep(include_current=False)` исключает текущее сообщение из
`history`; `TurnContextStep[Payload]` generic для доменного payload. Поля
`TurnFacts` добавлены в конец dataclass с дефолтами, поэтому существующее
позиционное конструирование продолжает работать.

## Alias'ы `Scope`

`Scope("query_id", aliases=("turn_id",))` принимает переименованное поле
корреляции. Первичное поле в приоритете; fallback на alias даёт
`UserWarning`, чтобы оставшиеся legacy-артефакты были видны.

## Cleanup и инспекция сессии

- `CleanupStep` — типизированная база для delete-only шагов;
  `CleanupPlan(terminal, scoped=..., keyed=..., scope=...)` объединяет scoped-
  и `ArtifactKey`-cleanup в одном шаге. Оба экспортируются из
  `reactifact.recipes`.
- `await chat.session(id)` возвращает read-only `SessionView` с `.context` и
  `.checkpoints()` для тестов/диагностики. Фабрика ресурсов на ход не
  вызывается.

## Lifecycle приложения

`Chat`, созданный через `app.chat()`, наследует lifecycle `Application`.
Входите через `async with app` (или FastAPI lifespan), а не `async with chat`;
`async with chat` всё ещё работает — он сам войдёт во владеющий app.
`app.chat(config=...)` заменяет конфиг приложения целиком и сохраняет
lifespan из переданного конфига.

## Чек-лист обновления

- [ ] Обновите зависимость; публичный API не удалялся.
- [ ] Если JSON-контракты хранятся снапшотами, учтите новый ключ `reads` и
      читаемые строки условий.
- [ ] Если проверяли `read.condition is my_lambda`, используйте
      `read.describe()` или `Condition.predicate(...)`; поведение в рантайме
      не изменилось.
- [ ] В enum-ветках уберите смешанные строковые/enum-ключи и полагайтесь на
      `.value`-лейблы.
- [ ] Для app-owned lifespan держите `async with app` (или FastAPI lifespan)
      вокруг вызовов чата.
- [ ] Прогоните `pytest`, `mypy`, `ruff check` и тесты контрактов/UI.
