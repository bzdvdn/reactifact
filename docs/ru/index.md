# reactifact

**Аудируемые агенты для Python.** Стройте **knowledge-ассистентов** по докам,
таблицам и вебу — там, где путь к ответу зависит от вопроса и графом не
ложится. Каждый ответ вычисляется, версионируется и воспроизводим — а не строка,
которой приходится верить.

> **Это:** Python-библиотека (3 core-зависимости) · один процесс · типизированные
> версионируемые артефакты с провенансом · детерминированный replay · работает
> офлайн, без API-ключа
> **Это не:** managed-платформа · распределённая очередь задач · готовый
> маркетплейс агентов/инструментов

**Недавнее (0.47.0)** — аддитивный операционный слой: `ToolPolicy` → HITL,
очередь quarantine и retention, PostgreSQL effect ledger/outbox, token-aware
компакция, общий `PostgresPool`, удобства trace-to-test, адаптеры
аттестаций/источников/warehouse, `ToolPacing` и `flow.chain`/`flow.fanout` —
sugar для типизированной проводки. Без breaking-изменений; см.
[CHANGELOG](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

## Выберите путь

| Что нужно | Начните с | Дальше |
| --- | --- | --- |
| Увидеть в деле (без API-ключа) | `reactifact demo` | [Quickstart](quickstart.md) |
| Проверить заявления о надёжности | `uv run python -m examples.reliability_proof` | [Replay](replay.md), [Durability](durability.md), [Claims](claims.md) |
| Собрать knowledge-ассистента | [База знаний](knowledge.md) + рецепты `add_search_sources`/`add_materialize_doc` / `examples/knowledge_formats` | [Sources](sources.md), [Примеры](examples.md) |
| Ставить эксперименты с агентами | [Ветвление](branching.md) + пример `forklab` | [Eval](eval.md), [Replay](replay.md) |
| Форкнуть checkpoint и сравнить альтернативы | `uv run python -m examples.fork_and_diff` | [Ветвление](branching.md), [Replay](replay.md) |
| Собрать web-приложение | `reactifact new app my-app` + [Quickstart](quickstart.md) | [Chat](chat.md), [FastAPI-шаблон](https://github.com/bzdvdn/reactifact/tree/master/reactifact/templates/fastapi_chat) |
| Встроить в существующий код | [Quickstart](quickstart.md) + `recipes.llm_step` | [Concepts](concepts.md), [Effects](effects.md) |
| Понять модель | [Почему reactifact](why-reactifact.md) | [Concepts](concepts.md), [Сравнение](comparison.md) |
| Эксплуатировать/отлаживать | [Observability](observability.md) | [Replay](replay.md), [CLI](viz.md) |

Вопрос вроде *«почему в Q2 выросли инфраструктурные расходы?»* требует таблицы,
политики и страницы из веба — а *следующий* вопрос требует уже другого набора.
Reactifact моделирует это как **типизированный граф `Flow`**: ноды — типизированные
Python-функции, рёбра — типизированные артефактные порты с lifecycle-событиями, а
`flow.stage(...)` задаёт порядок фаз. Вы объявляете, какие артефакты существуют и
что ноды потребляют/производят; рантайм выводит диспетчеризацию из состояния —
без императивного `Command(goto=...)` и без одного общего `TypedDict`, который
все мутируют. Состояние — это типизированные артефакты. Каждый производный
артефакт ссылается на то, что его создало
(`Answer —supported_by→ Evidence —extracted_from→ Doc`), поэтому *«почему он так
сказал?»* — это запрос, а не догадка, а запуск воспроизводим (`context_hash`) и
проверяем (`reactifact replay --verify`).

<details>
<summary><strong>Если вы знаете FastAPI…</strong> — типизированные модели, внедрение зависимостей и test client, без обязательного HTTP</summary>

Форма знакомая: типизированные модели, объект приложения, внедряемые зависимости
и test client. Разница в том, что обработчики реагируют на изменения состояния,
а не на URL.

| FastAPI | reactifact |
| --- | --- |
| `FastAPI()` / `APIRouter` | `flow.compile()` / `Application` |
| pydantic-модели request/response | артефакты + `seed_type`/`answer_type` |
| типизированная сигнатура endpoint'а | `Flow.node(...)` + return annotation |
| `Depends` / overrides зависимостей | типизированные параметры из `RuntimeResources` / `app.override(...)` |
| `TestClient` | `app.test_client()` / `Chat.test_client()` |
| HTTP-запрос → handler | изменение состояния → подходящие шаги |

Не всё переносится: HTTP не обязателен, один артефакт может разбудить
несколько шагов, а ход может приостановиться для человека (`PendingQuestion`).
Но для «типизированного приложения с DI» это гораздо ближе, чем очередь задач.
</details>

## Сверх этого: проверяемый ответ

[`examples/fintech_audit`](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit) — CSV транзакций, CSV
бюджета и документ политики, **без API-ключа**. Число никогда не считает модель;
это делает обычный Python, а ответ связан со своими доказательствами:

```text
variance vs budget: +12.5%   ($45,000 факт vs $40,000 бюджет, порог 10% → превышен)
answer sha256 5461290d…  ·  context sha256 24449f6f…

повторный прогон даёт тот же хеш — или проверьте сохранённый запуск:
  reactifact replay <store> --session <id> --verify 24449f6f…
```

![fintech_audit demo: вариация, ответ и воспроизводимый context hash — повторный прогон печатает тот же хеш.](../img/fintech-audit-short.gif)

Одно offline-доказательство для provenance + детерминированного replay,
outbox redelivery и trace → отредактированного regression-сценария:
`uv run python -m examples.reliability_proof` (исходник:
[`examples/reliability_proof.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/reliability_proof.py)).

## Как это работает

```text
                                   EVENT (created/updated)
                                          │
                                          ▼
CONTEXT ───────► ARTIFACTS ──► NODES REACT ──effects──► EFFECTS
   ▲                 │                                            │
   │                 │                                            │  compile
   └────── CONTEXT' ◄────────────────┘ PATCH ◄────────────────────┘
```

Вы описываете _какие данные существуют_, _какие артефакты есть_ и _что агенты
могут с ними делать_. Остальное делает runtime.

## Ментальная модель

| Традиционный агент               | reactifact                                                           |
| -------------------------------- | ----------------------------------------------------------------- |
| Программа идёт по графу/плану    | Агенты **реагируют на изменения состояния**                       |
| Сообщения — строки               | **Типизированные артефакты** (`Claim`, `Evidence`, `Answer`, …)   |
| Оркестрация явная                | Оркестрация **выводится из состояния**                            |
| Компонент _возвращает_ результат | Нода **возвращает типизированные артефакты** (`Effects` — низкоуровневый escape hatch) — runtime компилирует один патч |
| Ретраи/откаты вручную            | Контекст **версионируется** (коммиты как в git, diff, checkout/at) |
| «Кто это произвёл?» теряется     | **Провенанс** связывает каждый производный артефакт с его входами |

## Почему effects вместо «вернуть изменение»?

В центре цикла — то, как шаг вносит изменение. Многие фреймворки просят
единицу работы _вернуть_ результат, а какой-то оркестратор применяет его.
reactifact переворачивает авторство: шаг **формулирует, что должно
измениться**, через `effects` (create / update / delete / link / upsert); runtime
компилирует набор эффектов в один атомарный патч — либо применяется весь шаг,
либо ничего.

```python
async def run(self, doc: Document, turn: Turn, effects: Effects) -> Answer:
    evidence = effects.create(Evidence(...), id="evidence:q1")
    answer = effects.create(Answer(...), id="answer:q1")
    evidence.link("extracted_from", doc)
    answer.link("supported_by", evidence)
    effects.update(turn, status="answered")
    return answer
```

Поскольку handle — это объекты, а не id, одно выражение может ссылаться на
артефакт, созданный другим. А так как компиляцией владеет runtime, ручной
сборки `Patch` не бывает. Участие человека — просто ещё один эффект
(`Ask(...)`). Подробнее — в [Почему reactifact](why-reactifact.md) и в
[контракте шага](effects.md).

## Почему артефакты вместо сообщений?

Сообщения непрозрачны; артефакты инспектируемы. Объект `Evidence` знает свой
текст, источник и оценку. Благодаря провенансу runtime отвечает на вопрос
_«почему агент так сказал?»_, проходя по связям
`Answer —supported_by→ Claim —derived_from→ Evidence —extracted_from→ Doc`.

## Почему версионируемый контекст?

Каждый запуск — это коммит:

- **Diff** — что именно изменилось между двумя ходами.
- **Rollback** — отменить неудачный шаг и перезапустить с чистого состояния.
- **Детерминированные повторы** — та же история даёт тот же результат.
- **Инспектируемость** — полная, запрашиваемая история всего, что произошло.

## Требования

- Python 3.11–3.14 (`.venv` управляется через `uv`; CI гоняет весь набор тестов на всех четырёх).
- `pydantic` для моделей артефактов; FastAPI/uvicorn — только для web-примеров.

## Быстрый старт

Два агента, и между ними не объявлено ни одной связи в графе — второй
реагирует потому, что появился результат первого, а ответ несёт *доказательство*
того, откуда он взялся:

```python
from pydantic import BaseModel

from reactifact import (
    Artifact, Budget, Context, Flow, Linked, RunConfig, RuntimeResources, SUPPORTED_BY,
)


class Question(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


DOCS = {
    "refund": "Возврат возможен в течение 14 дней с момента покупки.",
    "pricing": "Тариф Pro — $49/месяц при годовой оплате.",
}


def find_evidence(question: Question) -> Evidence | None:
    hit = next((v for k, v in DOCS.items() if k in question.text.lower()), None)
    return Evidence(text=hit) if hit is not None else None


def answer_from_evidence(evidence: Artifact[Evidence]) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=evidence.data.text), id=f"answer:{evidence.id}"),
        links=((SUPPORTED_BY, evidence),),
    )


flow = Flow("qa")
question = flow.input(Question)
evidence = flow.node(find_evidence, inputs={"question": question}, name="find_evidence")
answer = flow.node(
    answer_from_evidence,
    inputs={"evidence": evidence},
    name="answer_from_evidence",
)
flow.output(answer)
app = flow.compile(config=RunConfig(budget=Budget(max_runs=10)))

ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="какая у вас политика возврата?"))
app.run_context(ctx)

result = ctx.latest(Answer)
evidence_artifact = ctx.related(result.id, "supported_by")[0]
print(result.data.text)
print("supported_by:", evidence_artifact.data.text)
```

Это весь цикл: **создан артефакт → агенты реагируют → применён патч → версия
контекста продвинулась**. Всё остальное в этой документации надстраивается над
этим циклом.

Хотите чего-то ближе к реальному приложению? [Quickstart](quickstart.md) —
три рабочих, проверенных сниппета: tool-calling агент, поиск по своим
документам, чат-бот с сохраняемыми сессиями — каждый со ссылкой на полный
пример, из которого он урезан.

## Куда дальше

**Понять идею**

- [Почему reactifact](why-reactifact.md) — _дизайн-аргумент_: почему effects, почему
  без графа, почему детерминизм, почему версионируемое состояние.
- [Сравнение](comparison.md) — reactifact vs LangGraph/CrewAI по пунктам, и когда
  reactifact *не* стоит использовать.
- [Concepts](concepts.md) — Context, Artifact, Patch, Flow, ноды/порты.

**Строить на этом**

- [Quickstart](quickstart.md) — три рабочих сниппета: tool-calling агент,
  поиск по своим документам, чат-бот с сохраняемыми сессиями.
- [Sources](sources.md) — откуда агенты берут информацию.
- [База знаний](knowledge.md) — code-first ingestion/retrieval: коннекторы,
  инкрементальная индексация, SQLite/Qdrant, hybrid-поиск.
- [Providers](providers.md) — как подключить LLM/эмбеддер/провайдер
  изображений/речи в `RuntimeResources`.
- [Recipes](recipes.md) — готовые search fan-out, материализация референсов,
  машины состояний жизненного цикла.
- [Patterns](patterns.md) — переиспользуемые паттерны (reflection,
  map-reduce, supervisor, …), каждый — на конкретном примере.

**Эксплуатировать**

- [Observability](observability.md) — трейс каждого запуска: агентские спаны,
  чтения/записи, LLM-вызовы; офлайн-дашборд или экспорт в Langfuse/Postgres;
  **коррелированные логи** (`configure_logging()`) несут `run_id`/`session_id`,
  а `generation`/`agent` — на соответствующих участках работы.
- [Устойчивость и resume](durability.md) — прогон на сессии переживает рестарт
  процесса; что значит «at-least-once» и как сделать produce идемпотентным;
  **дедлайны и graceful shutdown** (`Budget.max_seconds` — жёсткий,
  `request_stop()`/`ashutdown()`, `active_runs()` для readiness).
- [Диагностика проблем](troubleshooting.md) — «агент не запустился» / «запустился
  дважды» / «run остановился раньше времени» — по симптомам, не по фичам.
- [Evaluation](eval.md) — многоуровневая оценка финального `Context`
  (качество evidence, provenance grounding, корректность вычислений, …).
- [Branching & merge](branching.md) — форк состояния, исследование
  альтернатив, трёхстороннее слияние с явными конфликтами.
- [Replay](replay.md) — детерминированная реконструкция «почему агент
  ответил именно так», без повторного запуска агентов.
- [Visualization & CLI](viz.md) — Mermaid-диаграммы графа артефактов и трейса
  запуска; CLI-утилиты `reactifact`.
- [API reference](api.md) — все верхнеуровневые символы, по строке на каждый.

**Посмотреть в деле**

- [Examples](examples.md) — тринадцать запускаемых примеров, которые можно запустить.
- [Port matrix](port-matrix.md) — какой классический паттерн LangGraph/CrewAI/DSPy
  соответствует какому примеру.
- [Design notes](design-notes/adaptive.md) — более глубокое обоснование
  адаптивного [планировщика](design-notes/adaptive.md); модель компиляции
  effects → Patch описана в [English design note](../en/design-notes/patches.md)
  (пока не переведена — это архивный лог обсуждения, актуальное поведение уже
  в [effects.md](effects.md)).
