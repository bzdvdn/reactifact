# Зачем reactifact — одна модель от скрипта до агентского приложения

Это дизайн-аргумент, а не список фич. reactifact даёт небольшую Python-поверхность
— типизированные модели, `Flow` из типизированных портов и нод, инжектируемые
зависимости — и один runtime, масштабирующийся от скрипта до мульти-агентного
сервиса с сессиями, HITL и наблюдаемостью.

Нет императивной `Command`. Нет одного универсального `TypedDict`-состояния.
Ваш `Flow` — это граф, но его вершины — типизированные Python-ноды, а рёбра —
типизированные артефактные порты и stages; поэтому runtime выводит
диспетчеризацию из состояния, а не из написанных вручную рёбер.

## Всё приложение — это `Flow` + `Application`

Начните с типизированных артефактов, Flow и одной ноды — это уже исполняемая
программа:

```python
from pydantic import BaseModel
from reactifact import Flow, LLMProvider, RunConfig, RuntimeResources


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question, llm: LLMProvider) -> Answer:
    text = await llm.reply(user=question.text)
    return Answer(text=text or "")


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)

app = flow.compile(
    config=RunConfig(resources=RuntimeResources.from_env(), traces=True)
)
result = app.run(Question(text="why did costs grow in Q2?"))
```

`Flow` владеет определением: типизированные входы/выходы, порты, ноды, stages и
рецепты. `flow.stage(...)` группирует ноды в упорядоченные фазы исполнения с
quiescence barrier и опциональным re-entry; `flow.compile()` валидирует и
фиксирует определение; `Application` исполняет его.
Тот же app управляется разными способами:

```python
# not-run: illustrative — app из фрагмента выше
app.run(seed)                 # один запрос, один RunResult
await app.arun(seed)          # async-форма
app.http()                    # FastAPI: /run, /stream, /docs, /contracts
chat = app.chat(store="sessions.db")
await chat.invoke("and next month?", session_id="u1")
```

Нет отдельного «framework app», который нужно принимать, и нет переписывания при
превращении скрипта в HTTP-сервис или диалог.

## Типы — это контракт

Нода объявляет типизированные входы и аннотацию возврата; это обычные
Python/Pydantic-модели:

```python
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(
    question: Question,
    table: Artifact[Table],
    policy: Artifact[Policy],
) -> Linked[Artifact[Answer]]:
    ...
```

Runtime проверяет результат по аннотации возврата, коммитит его как
типизированный артефакт и будит нижестоящие порты. `flow.validate()` проверяет,
что все нужные входы/выходы достижимы, до запуска; mypy видит те же модели.

Практическая разница со stringly-typed состоянием: нет `state["some_key"]` и
скрытой runtime-формы. Проводка тоже явная: `.changed` / `.where(...)` /
`.debounce()` на портах, `node.case(Model)` для union-результатов,
`flow.join(..., key=...)` для коррелированных all-of пробуждений.

## Injection, а не глобалы

Ноды и инструменты получают зависимости по типу: провайдера, каталог, клиента.
Регистрируйте их один раз на `RuntimeResources`; тесты заменяют их без
monkeypatch:

```python
# not-run: illustrative — Catalog это ваш тип
from reactifact import RuntimeResources


@tool
async def price(item: str, catalog: Catalog) -> str:
    return str(catalog.price(item))


resources = RuntimeResources.from_env()
resources.register(Catalog, Catalog("prices.csv"))
app = flow.compile(config=RunConfig(resources=resources))
app.override(LLMProvider, FakeLLM())
```

`Injected[T]` помечает неоднозначную зависимость; `ResourceKey` в
`Annotated[T, KEY]` покрывает дубликаты, списки, callable или скаляры.
Отсутствующий обязательный сервис даёт `MissingResourceError`; `T | None` —
явная опциональная зависимость.

## Без `Command`

Решения о пути — это данные:

- нода просыпается на свои порты; ветвление union-результата — `node.case(Model)`;
- `flow.any_of(...)` / `flow.join(...)` выражают альтернативы и барьеры;
- `add_router(...)` добавляет классификатор с детерминированным fallback;
- пауза для человека — артефакт `PendingQuestion`: `Human[T]` в ноде для
  типизированного ответа через `ctx.resume(question_id, value)` или
  `PendingQuestion` + `add_approval_interpreter` для free-text чата с
  `resume_pending=True`;
- цикл — это цикл артефактов, ограниченный `Budget` и объявленный через
  `allow_cycles`, если он ожидаем.

Нет императивной инструкции «перейти к ноде X», которую нужно синхронизировать с
состоянием.

## Без одного `TypedDict`-состояния

reactifact хранит `Context` из **типизированных артефактов** вместо одного общего
объекта состояния:

| LangGraph-подобное состояние | reactifact |
| --- | --- |
| один общий объект, часто `TypedDict` | много типизированных артефактов с id/version |
| нода читает/меняет ключи | нода объявляет типизированные входы (`Artifact[T]`, `list[Artifact[T]]`) |
| форма проверяется соглашением/тестами | Pydantic-валидация при коммите + валидация Flow |
| «кто это изменил?» через логи | провенанс-связи в коммитах |
| каждая нода видит всё состояние | нода видит только объявленные порты/ресурсы |
| параллельные записи требуют reducers | несколько producer'ов одного типа нормальны; один атомарный патч на ноду |

Если домен действительно является одним документом — моделируйте его одним
артефактом. Branch/merge и replay работают с артефактами, а не с непрозрачным
словарём.

## Возвращаемые изменения, не мутация

Нода не мутирует общее состояние на месте. Она возвращает типизированный
результат: `Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, `Outbox` или
модель. Runtime компилирует всё множество в один атомарный патч — либо всё
применяется, либо ничего.

```python
# not-run: illustrative
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Question, evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.text), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

Так как патч коммитится с reads/writes/relations, replay и провенанс не зависят
от отдельного слоя логирования. Низкоуровневый `Effects` остаётся внутри ноды для
пакетных/условных записей.

## Одна модель — любой масштаб

| Нужно | Те же строительные блоки |
| --- | --- |
| скрипт или job | `Flow` + `flow.run()` или `flow.compile(...).run()` |
| HTTP-сервис | тот же app + `app.http()` / `app.router()` |
| диалог | тот же app + `app.chat(store=...)` |
| несколько выходов/ветвлений | `node.case(Model)`, `flow.any_of`, `flow.join` |
| типовой паттерн | builder из `reactifact.recipes` (`llm_step`, `add_router`, `add_plan_execute`, …) |
| RAG / tools | `@tool`, `add_search_sources` / `add_materialize_doc`, `create_tool_agent` |
| подтверждение человеком | `Human[T]` / approval-рецепты |
| долгоживущие сессии | `SessionStore` + replay |
| оценка / эксплуатация | `ScenarioLab`, трейсы, метрики, online eval |

Нет «простого режима», который потом придётся заменить «продвинутым». Flow из
одной ноды остаётся Flow; ветвление, tool-loop или сессия не меняют модель.

## Всё в одном месте

| Слой | Что в коробке |
| --- | --- |
| **Flow и рецепты** | `Flow`, типизированные порты/ноды, `node.case`, `flow.join`, builder'ы рецептов |
| **Tools и interop** | `@tool`, `create_tool_agent`, `ToolLoop` (типизированные события), `ObservationStore`, `ToolPolicy`, MCP client/server, A2A |
| **Сессии и чат** | `SessionStore`, `Chat`, streaming/history, HITL-ходы |
| **Трейсы и метрики** | `Tracer`/`TraceStore`, спаны, LLM/tool-вызовы, дашборды, OTLP/Langfuse, метрики |
| **Оценка** | `ScenarioLab`, `Dataset` + детерминированные метрики + LLM-судьи, online eval, `reactifact check` |
| **Знания** | опциональный `reactifact.knowledge`: connectors → chunks → гибридный поиск → индексы, `IndexSource` |
| **Долговечность и replay** | коммиты, checkpoints, `SessionStore`, `replay`, `branch`/`merge`, детерминированный `context_hash` |
| **Безопасность и контроль** | бюджеты, ретраи, guardrails, authz, квоты, `ToolPolicy`, HITL |
| **Транспорты** | CLI, FastAPI, daemon, MCP, A2A; `app.http()`, `app.chat()` |

Опциональные части (FastAPI, Postgres, Qdrant, MCP, A2A) — extras с ленивым
импортом, поэтому ядро остаётся dependency-light. Превращение Flow в чат или
scheduled job — вызов метода, а не переписывание.

## Что вы получаете

| Свойство | На практике |
| --- | --- |
| **Типизированное состояние** | `Claim`, `Evidence`, `Answer`, `Calculation` — схемы, не строки |
| **Провенанс** | каждый производный артефакт ссылается на входы; ответ аудируется без промпта |
| **Версионируемая история** | каждый запуск — коммит: `diff`, `at`/`checkout`, `branch`, three-way `merge`, детерминированный replay |
| **Реактивное расписание** | следующая нода следует из типизированных портов/артефактов |
| **Детерминизм где важно** | расчёты в Python; LLM рассуждает и пишет |
| **Production-контроль** | бюджеты, ретраи, guardrails, авторизация, подтверждения, квоты |
| **Наблюдаемость** | трейсы, спаны, tool-вызовы, токены/стоимость, метрики, online eval |
| **Тестируемость** | `ScenarioLab`, `FakeLLM`, record/replay, `test_client()` |
| **Тонкий слой приложения** | `Flow`, `Application`, `Chat`, `@tool`; нет framework app |
| **Без lock-in** | dependency-light ядро; FastAPI/Postgres/MCP/vector stores — опциональные extras |

## Граф всё равно есть — вы его просто не рисуете

Под капотом всегда есть граф зависимостей: типизированные порты и артефакты — это
рёбра, runtime по нему идёт. Разница в **авторстве**: вы объявляете типизированные
порты и ноды, и граф не может разойтись с кодом.

## Когда reactifact не подходит

- **Действительно фиксированный скрипт.** Если последовательность не зависит от
  данных, обычный Python проще.
- **Managed-платформа сегодня.** reactifact — библиотека: нет hosted execution,
  admin UI и enterprise-контракта.
- **Большая готовая экосистема.** У LangGraph и CrewAI больше интеграций;
  reactifact намеренно маленький и code-first.
- **Нет интереса к детерминизму, провенансу и аудиту.** Если достаточно «модель
  как-то разобралась», эта церемония ничего не даёт.

Всё остальное — ассистенты, собирающие доказательства, проверяющие утверждения,
считающие, соблюдающие бюджеты, спрашивающие человека и аудируемые позже — это
случай, для которого reactifact и построен.
