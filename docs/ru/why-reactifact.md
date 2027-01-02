# Почему reactifact

Это дизайн-аргумент за API: почему типизированный реактивный рантайм, а не
императивный граф, один общий изменяемый объект состояния или гора логов вокруг
вызова LLM.

> **В одном абзаце.** Reactifact начинается с типизированных артефактов и нод,
> которые их преобразуют. Рантайм выводит следующий шаг из того, какие артефакты
> существуют, коммитит один атомарный патч на ноду, хранит запрашиваемую цепочку
> провенанса и записывает воспроизводимый `context_sha256`. Один и тот же `Flow`
> запускается как скрипт, HTTP-сервис, чат или daemon — без смены модели и без
> второй копии определения графа.

## Три проблемы, на которые это отвечает

1. **Граф становится второй реализацией.** Фиксированная форма `fetch -> verify
   -> answer` хороша как схема, но реальные вопросы поддержки, ops и финансов
   идут разными путями в зависимости от входа. Ручные рёбра превращаются во
   вторую копию бизнес-логики.
2. **Один изменяемый объект состояния прячет контракт.** Общий `TypedDict`
   удобен для трёх нод. Потом любая нода может читать и писать всё, форма
   становится фактом рантайма, а не проверяемым контрактом, а вопрос «кто
   изменил это поле?» превращается в археологию логов.
3. **Трейс — ещё не receipt.** Транскрипт сообщений не объясняет, откуда взялось
   вычисленное число, и не даёт CI перезапустить то же состояние позже.

## Ставка: типы — это граф

`Flow` объявляет типизированные входы и монтирует типизированные Python-ноды.
Параметры ноды — это чтения; аннотация возврата — её выходной контракт. Runtime
будит зависимые ноды по **наличию артефактов и lifecycle-событиям**, а не по
инструкции `Command(goto="node")`.

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Draft(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def draft(question: Question) -> Draft:
    return Draft(text=question.text.strip())


def finish(draft: Draft) -> Answer:
    return Answer(text=draft.text.upper())


flow = Flow("qa")
question = flow.input(Question)
answer = flow.chain(question, draft, finish)
flow.output(answer)

result = flow.run(Question(text="hello"))
print(result.latest(Answer).data.text)  # HELLO
```

Ноды знают только те артефакты, которые потребляют и производят; им не нужно
импортировать друг друга по имени. Поэтому новая ветка или новый источник позже
не требуют переписывать проводку существующих нод. Полная поверхность `Flow` +
`Application` — в [Quickstart](quickstart.md), рецепты по задачам — в
[Cookbook](cookbook.md).

## Что из этого следует

### Управление потоком — это данные, а не строковые target'ы

Здесь нет `Command(goto=...)`: ветку выбирает union-возврат + `node.case(Model)`
или предикат порта `.where(...)`. Статические ветви — `flow.fanout(...)` /
`flow.any_of(...)` / `flow.join(...)`; динамические пачки — возврат
`list[Artifact[T]]` или рецепт `map_reduce`. Поздняя стадия может вернуться в
раннюю через `flow.stage(..., reopen=True)` + feedback-артефакт.

Полная таблица соответствий — включая `Send`, interrupts и циклы — в
[Управлении потоком](control-flow.md).

### Никакого одного `TypedDict`-состояния

`Context` хранит типизированные версионируемые артефакты вместо одного общего
словаря:

| Состояние в стиле LangGraph | reactifact |
| --- | --- |
| один общий объект, часто `TypedDict` | много типизированных артефактов с id/версией |
| ноды читают/меняют ключи | ноды объявляют типизированные входы (`T`, `Artifact[T]`, `list[Artifact[T]]`) |
| форма проверяется соглашением | Pydantic-валидация на коммите + `flow.validate()` до запуска |
| «кто это изменил?» — по логам | провенанс-связи записываются вместе с коммитами |
| параллельные записи требуют reducers | несколько producers — норма; один атомарный патч на ноду |

Если домен действительно является одним документом — моделируйте его одним
артефактом; рантайм не заставляет каждую ноду таскать весь мир.

### Возвращаемые изменения и один атомарный патч

Нода никогда не мутирует `artifact.data` и не собирает `Patch` руками. Она
возвращает типизированный результат: модель Pydantic, `Artifact`, `Linked`,
`Updated`, `Deleted`, `Human`, `Outbox` или их список/кортеж. Runtime компилирует
весь набор в один атомарный патч — либо применяется всё, либо ничего.

```python
# not-run: illustrative
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Artifact[Question], evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

`Effects` остаётся низкоуровневым escape hatch для пакетных/условных записей
внутри тела ноды; обычный код возвращает значения.

### Провенанс и replay — часть рантайма

Поскольку один и тот же патч записывает чтения, записи и явные связи, вопрос
«почему он так сказал?» — это запрос:

```python
# not-run: illustrative — answer is the returned artifact
context.sources(answer)
context.related(answer.id, "supported_by")
```

У каждого запуска есть канонический хеш состояния (`context_sha256`), а
проверить его можно через `reactifact replay --verify`; production-трейс
превращается в regression-сценарий через `TraceScenario` / `ScenarioLab`. См.
[Replay](replay.md), [Тестирование](testing.md) и offline-пример
[`reliability_proof.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/reliability_proof.py).

## Одна модель на любом масштабе

| Задача | Те же строительные блоки |
| --- | --- |
| скрипт или job | `Flow` + `flow.run()` или `flow.compile(...).run()` |
| HTTP-сервис | тот же app + `app.http()` |
| разговор | тот же app + `app.chat(store=...)` |
| daemon или MCP-сервер | `app.daemon(...)`, `create_mcp_server(...)` |
| ветвления / joins / динамическая работа | `node.case`, `where`, `flow.fanout` / `join`, `list[Artifact[T]]`, `map_reduce` |
| известный паттерн | `reactifact.recipes` (`llm_step`, `add_router`, `add_plan_execute`, `add_reflection_loop`, …) |
| RAG / инструменты | `reactifact.knowledge`, `@tool`, `create_tool_agent`, `ToolLoop` |
| human approval | `Human[T]` / `PendingQuestion` / approval-рецепты |
| тестирование и оценка | `ScenarioLab`, `Dataset`, детерминированные метрики, LLM-судьи, `reactifact check` |
| эксплуатация | trace store/dashboard, contracts-страница, online eval, метрики, replay |

Нет «простого режима», который потом придётся заменить «продвинутым». Flow из
одной ноды остаётся Flow; ветвление, tool-loop или сессия не меняют модель.

## Что 0.47 добавила в ту же модель

Ядро не изменилось — созрела операционная петля вокруг него:

- `flow.chain(...)` / `flow.fanout(...)` — sugar для типизированной проводки;
- `ToolPolicy` → HITL bridge, approval-схемы и типизированный `Chat.respond`;
- contracts schema v2 с историческими `as_of` / `review_within`, Expectations
  dashboard, snapshot/diff;
- явные quarantine-маркеры, проброс owner, очередь ревью и ограниченный retention;
- `create_observability_router` / `mount_observability` для traces, contracts,
  metrics, online eval и knowledge под одним префиксом/auth;
- live SSE-обновления трейсов, multi-run compare, trace-to-scenario с редакцией;
- общий `PostgresPool` и real-PostgreSQL conformance, бизнес-ключевой effect
  ledger + outbox dispatcher, провайдерные token-счётчики, token-aware компакция,
  warehouse table snapshots и верификаторы аттестаций.

См. [CHANGELOG](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md)
и [Claims & proof](claims.md).

## Граф всё равно есть — вы его просто не рисуете

Под капотом всегда есть граф зависимостей: типизированные порты и артефакты —
это рёбра, runtime по нему идёт. Разница в **авторстве**: вы объявляете
типизированные порты и ноды, и граф не может разойтись с кодом, а каждый запуск
оставляет доказательства того, что состояние и путь соответствовали этим
объявлениям.

## Когда reactifact не подходит

- **Действительно фиксированный скрипт.** Если последовательность не зависит от
  данных, обычный Python проще и короче.
- **Managed-платформа сегодня.** reactifact — библиотека: нет hosted execution,
  admin UI и enterprise-контракта.
- **Глубокие инвестиции в существующий LangGraph.** Переписывать рабочий граф
  ради архитектурной чистоты редко окупается; reactifact лучше для нового агента
  или постепенной миграции. Мост — в [Управлении потоком](control-flow.md).
- **Большая готовая экосистема коннекторов/векторных баз.** LangChain/LlamaIndex
  шире; reactifact намеренно маленький, code-first и с тремя core-зависимостями.
- **Нужен event-sourced граф объектов с динамическими relation behaviors и
  fork-and-diff как основной моделью.** Ближе [ActiveGraph](https://github.com/yoheinakajima/activegraph);
  честное сравнение — в [Сравнении](comparison.md).
- **Нет интереса к детерминизму, провенансу и аудиту.** Если достаточно «модель
  как-то разобралась», эта церемония ничего не даёт.

Всё остальное — ассистенты, собирающие доказательства, проверяющие утверждения,
считающие в Python, соблюдающие бюджеты, спрашивающие человека и аудируемые
позже — это случай, для которого reactifact и построен.

## Доказательства и следующие шаги

- Запустить offline proof: `uv run python -m examples.reliability_proof`
- Форкнуть checkpoint и сравнить альтернативы: `uv run python -m examples.fork_and_diff`
- Посмотреть рецепты по задачам в [Cookbook](cookbook.md)
- Сравнение с LangGraph, CrewAI и ActiveGraph — в [Сравнении](comparison.md)
