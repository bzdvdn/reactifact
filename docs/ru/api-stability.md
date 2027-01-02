# Стабильность API

reactifact — pre-1.0 (`0.x`) и часто выпускает аддитивные релизы. Эта страница —
контракт того, что может измениться между minor-версиями, чтобы приложение могло
зафиксировать версию и понимать, на какие части оно опирается.

План заморозки 1.0 в [roadmap](../roadmap.md) определяет три уровня. Они
применяются уже сегодня как review-политика для каждого PR — заморозка
начинается до 1.0, а не в момент её наступления.

## Уровни

### Core — заморожен жёстче всего

Типизированный graph runtime и его модель состояния:

- `Context`, `Artifact`, `ArtifactKey`, `View`
- `Flow`, `FlowStage`, `NodeHandle`, `Port` (`InputPort`, `AnyOfPort`),
  lifecycle-порты, `Stage`/`StagedSchedule`
- `Effects`, `Handle`, операции `Patch` (`Create`, `Update`, `Delete`,
  `Link`, `Unlink`, `Relation`), `Linked`
- `Application`, `RunConfig`, `RuntimeResources`, `Budget`, `RunResult`,
  `RunOutcome`, `RunStats`
- `Source`, `Tool`, `FunctionTool`, `ToolOutput`, `Injected`, `Unscoped`,
  `Depends`
- связи провенанса и `AuditReport`/`build_report`/`context_hash`
- HITL/outbox: `Human`, `PendingQuestion`, `PendingAction` (включая исходы
  `pending`/`dispatched`/`failed`/`unknown` и `receipt`), `Outbox`,
  `DispatchOutcome`, `DispatchFailedError`, `DispatchUnknownError`
- `register_type`, `validate_contracts`, validation reports

Изменения здесь ограничены:

- **аддитивными** опциями с дефолтами (новый опциональный keyword, новый метод
  порта, новый тип артефакта);
- **deprecation** (зафиксирована в `CHANGELOG.md`, старый вариант живёт минимум
  один minor-релиз с заметкой о миграции);
- **breaking change** только с migration guide
  (`docs/en/migration-<ver>.md`) и явной записью в `CHANGELOG.md`.

### In the box — стабильно, но развивается быстрее

`ScenarioLab` и pytest plugin, `Tracer`/`TraceStore`/dashboard/exporters,
провайдеры, рецепты, eval/датасеты/судьи, knowledge ingestion/retrieval,
masking, guardrails, authz/quota, MCP, A2A, web/chat-адаптеры, `ToolLoop` и
`ToolPolicy`.

Аддитивные изменения здесь нормальны. Удаления и изменения сигнатур всё равно
следуют тому же правилу deprecation, что и Core.

### Recipes — самый быстрорастущий слой

Builder'ы и опции `reactifact.recipes`. Новые рецепты и опции аддитивны;
существующие конструкторы рецептов сохраняют имена keyword-аргументов. Рецепты
могут получать новые опциональные аргументы в minor-релизе без периода
deprecation, но удаление или переименование существующего аргумента подчиняется
правилу deprecation для Core.

## Как политика применяется

`tests/test_public_api.py` фиксирует две вещи в
`tests/fixtures/public_api.json`:

1. **Каждый module-level `__all__`** пакета (кроме `legacy` и
   `templates`) — добавления модулей, добавления и удаления символов ломают тест,
   пока snapshot не обновят осознанно.
2. **Форму параметров каждого класса/функции, экспортируемых из `reactifact`**
   (имя, kind, required) — удалённый параметр, изменённый kind или новый
   обязательный параметр являются breaking change.

Тот же модуль проверяет списки Core-уровня в коде. PR, меняющий публичную
поверхность, должен включать обновлённый snapshot в diff:

```bash
.venv/bin/python tests/test_public_api.py --update
# или
UPDATE_PUBLIC_API=1 .venv/bin/python -m pytest tests/test_public_api.py
```

`tests/test_version.py` дополнительно проверяет, что версия в `pyproject.toml`,
метаданных установленного дистрибутива, `reactifact.__version__` и новейшей
секции `CHANGELOG.md` совпадает, чтобы релиз не ушёл с устаревшей строкой
версии.

## Чего это не обещает

- Snapshot фиксирует имена и форму параметров, но не поведение, дефолты или
  type-семантику. Поведение закреплено contract-сьютом из
  [Scheduler semantics](scheduler-semantics.md) и claim-to-test сопоставлением в
  документации.
- Опциональные extras (`knowledge-pdf`, `pg`, `sandbox`, …) и их внешние SDK —
  это зависимости, а не часть данной поверхности.
- `reactifact.legacy` существует только как замороженный reference
  канонизации и намеренно исключён из public API snapshot.

## Процесс deprecation

1. Добавьте новое написание рядом со старым; старое продолжает работать.
2. Отметьте старое имя в docstring и добавьте заметку `Deprecated` в
   `CHANGELOG.md` с указанием замены и ближайшей версии удаления.
3. Удалите его в более позднем minor-релизе с migration guide и записью
   `CHANGELOG.md` в разделе `### Removed`.
4. Обновите API snapshot в том же PR, что и удаление.
