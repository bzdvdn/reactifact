# Переезд с LangGraph / CrewAI / LlamaIndex / обычного Python

Переезжать целиком не нужно. Рекомендованный путь — **перенести один кусок,
держать его рядом со старым кодом и расти оттуда**: reactifact — это
библиотека, она композируется с тем, что уже работает. Эта страница — *как*;
[матрица портов](port-matrix.md) — *что во что отображается*, а каждый паттерн
ниже ссылается на запускаемый пример.

Если унести одну мысль:

> **Состояние первично, исполнение производно.** Вместо того чтобы рисовать, что
> выполнится дальше, вы описываете, какие артефакты существуют и что каждый
> агент потребляет/производит; рантайм решает, что запускать, по изменениям
> состояния.

## 0. Уже используете reactifact?

Эта страница — про перенос *других* фреймворков. Если вы обновляете сам
reactifact, начните с [гайда миграции 0.40](migration-0.40.md) (затем
[0.38](migration-0.38.md), [0.35](migration-0.35.md) и более старые при
необходимости). Для совсем старого 0.1.x есть
[гайд 0.1.x → 0.20.0](migration-0.20.md).

---

## 1. Карта понятий

| У вас (LangGraph / LangChain / CrewAI / LlamaIndex) | reactifact |
| --- | --- |
| node + `add_edge` / `add_conditional_edges` | `Step` + `Type` — ребро *и есть* «кто потребляет этот тип» |
| общий `TypedDict`/dict state, мутируемый узлами | типизированные версионируемые `Artifact`'ы в `Context` |
| reducer (`Annotated[list, add]`) | `effects.create/update/link(...)`, компилируемые в один атомарный `Patch` |
| checkpointer / thread state | `Context` (git-подобный), `Session`/`SessionStore`, `context.branch()`/`merge()` |
| `interrupt()` / `Command(resume=...)` | `Ask(...)` → `PendingQuestion`, ответ через `Resume(...)` |
| subgraph / вложенный агент | `AgentAsTool` (изолированный вложенный рантайм) или `context.branch()` |
| conditional router / supervisor | `Consume.condition` / `Consume.by_field`, или `recipes.Router` |
| RAG-цепочка (retriever → prompt → LLM) | `Source` + `recipes.fan_out_sources` + `recipes.materialize_doc` + structured/LLM-шаг |
| tool loop (`create_react_agent`) | `ToolUseGroup`/`ToolUse` (или `ToolUseHITL` для approval'ов), либо `reactifact.tools.native` / `recipes.run_tool_loop` |
| `MemorySaver` + summary-узел | артефакты `Msg` + `context.view` + `recipes.WindowSummarizer`/`RollingDigestSummarizer` |
| callbacks / LangSmith / Langfuse | нативные трейсы (`reactifact.tracing`) + `redactor=`, экспорт в Langfuse/OTLP/Postgres |

## 2. Переносим один узел (до → после)

Узел LangGraph, который классифицирует, а затем отвечает:

```python
def classify(state):            # узел
    return {"route": "billing" if "invoice" in state["text"] else "general"}

def answer(state):              # узел
    return {"reply": llm(state["text"], route=state["route"])}

graph.add_edge(START, "classify")
graph.add_edge("classify", "answer")
```

В reactifact *рёбра исчезают* — шаг объявляет, что читает и производит, а
агент объявляет, что его будит:

```python
from pydantic import BaseModel
from reactifact import Artifact
from reactifact._step import Emit, step
from reactifact._group import Group
from reactifact.consume import Consume


class Question(BaseModel):
    text: str


class Route(BaseModel):
    thread_id: str
    kind: str


class Reply(BaseModel):
    text: str


@step
def classify(question: Artifact[Question]) -> Emit:
    kind = "billing" if "invoice" in question.data.text.lower() else "general"
    return Emit(Route(thread_id=question.id, kind=kind), id=f"route:{question.id}")


@step
def answer(route: Artifact[Route]) -> Emit:
    # этот шаг запускается, потому что создан Route
    return Emit(Reply(text="…"), id=f"reply:{route.id}")


classifier = Group(steps=[classify], on=Question, name="classifier")
answerer = Group(steps=[answer], on=Route, name="answerer")
```

`Emit` сохраняет явные id; возврат одной модели — короткая форма, когда
автоматического id достаточно. Шагу, которому нужны сырой trigger, request или
эффект-слот, можно передать один `inv: StepInvocation` вместо типизированных
параметров — это низкоуровневый escape hatch, а не обычный стиль.

Две вещи, на которые стоит обратить внимание — это и есть реальная работа при
переезде:

- **Право на запуск — это решение состояния, а не место в графе.** Старый граф
  говорил «answer идёт после classify». Здесь `answer` запускается, *потому что
  существует `Route`* — поэтому guard (`return None`, когда вход не готов) и есть
  механизм секвенирования, а не ребро.
- **Стабильные id.** `f"route:{question.id}"` делает повторные прогоны
  идемпотентными (§42) — одно и то же событие дважды не дублирует состояние. Это
  заменяет большую часть ручного учёта «уже сделано?».

## 3. State dict → артефакты

```python
# раньше: один растущий dict
state["facts"].append({"text": "...", "source": url})

# теперь: типизированные артефакты + провенанс
fact = effects.create(Fact(text="...", source=url))
fact.link("extracted_from", doc)
```

Ничего не мутируется на месте: update — это новая версия, поэтому
`context.diff(v1, v2)` — реальная операция, а провенанс
(`supported_by`/`derived_from`/…) — тот же граф, которым рантайм решает, что
перезапускать, а не логгер сбоку. См. `reactifact.recipes.changed_fields` / `downstream_fields`
— аргумент про пересчёт, сделанный наглядно.

## 4. Checkpointing, потоки, time-travel

- Диалоги сохраняйте через `SessionStore(FileKVBackend(...))` + `Chat`
  (`examples/knowledge`).
- Форкайте разведку через `context.branch()`, гоняйте агентов на каждой ветке и
  `merge()` обратно — с настоящим `MergeConflict`, когда обе ветки трогают один
  артефакт (`examples/forklab`).
- Воспроизводите прошлое состояние через `reactifact.replay` / `replay_context`;
  фиксируйте отпечаток прогона через `reactifact.audit.context_hash`
  (`examples/fintech_audit`).

## 5. Interrupt → human-in-the-loop

```python
# спросить
return Ask("Approve the refund?", kind="approve", id=f"approve:{qid}")
# ответить (из HTTP-хендлера / CLI)
context.resume(question.id, "yes")
```

Человек — просто ещё одна реакция (`PendingQuestion` — артефакт); тулы
гейтятся так же — см. `ToolUseHITL` (тул `@tool(destructive=True)`,
который выполняется только после одобрения) и `examples/devops`.

## 6. RAG-цепочка → источники

```python
from reactifact.recipes import fan_out_sources, materialize_doc

# внутри Step/Group: ищем по Sources, материализуем найденные документы,
# затем отвечаем по ним и связываем Answer --supported_by--> Doc.
refs = await fan_out_sources(context, query, owner_id=query_id, limit=5)
docs = [
    await materialize_doc(context, ref, doc_type=Doc)
    for ref in refs
]
```

В starter app (`examples/starter_app/agents/rag.py`) это три обычных реактивных
агента; `examples/knowledge` показывает полный пайплайн. Поиск — возможность
`Source` (filesystem/CSV/web или `KnowledgePipeline` + `IndexSource` для
векторного поиска), а не захардкоженная цепочка: меняете источник, агенты
остаются.

## 7. Tool-циклы

- Модель сама решает, какой тул вызвать, шаг за шагом: `ToolUseGroup` / `HITLToolGroup`
  (`examples/devops`).
- OpenAI-нативные `tools`/`tool_calls`: `reactifact.tools.native`
  (композируемые функции) или `recipes.run_tool_loop` для ограниченного,
  параллельного, mandatory-tool-aware цикла.
- Бюджеты и честные сбои идут бесплатно: `Budget(max_runs=…, max_tool_calls=…)`,
  а produce возвращает `None` вместо уверенной выдумки (§59).

## 8. «Всё или ничего» не обязательно (интероп)

- **Зовите reactifact из узла.** Ваш LangGraph-узел может собрать `Context`,
  прогнать `Runtime` и вернуть результат — переносите по одному
  аудируемому/вычисляющему шагу.
- **Отдайте reactifact наружу как MCP.** `app.as_tool(...)` оборачивает
  `Application` в `Tool`; `create_mcp_server([app.as_tool()], name="my-app")`
  отдаёт его любому MCP-клиенту — Claude, LangGraph, CrewAI — при этом ваша
  существующая оркестрация остаётся на месте:

```python
from reactifact.mcp import create_mcp_server

# LangGraph/CrewAI-приложение вызывает этот MCP-tool без переписывания;
# внутри reactifact `Tool` и MCP-инструменты композируются в обратную сторону.
server = create_mcp_server([app.as_tool(name="ask_reactifact")], name="my-app")
```

  `create_mcp_server(tools, context=ctx)` также умеет отдавать read-only
  ресурсы `context://artifacts/...`.
- **Сосуществуйте по задаче.** Оставьте оркестрацию там, где она работает;
  применяйте reactifact там, где важнее всего провенанс, детерминизм и
  аудируемость (форма [fintech_audit](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit)).

## 9. Ops-отображение

| Задача | reactifact |
| --- | --- |
| трейсинг | `Tracer(store=TraceStore(...))`, `LangfuseTracer`, `OTLPTracer`, `PostgresStore`; вычистка через `RuntimeResources(redactor=…)` |
| сессии | `SessionStore` поверх `FileKVBackend`/`SQLiteKVBackend`/`PostgreSQLKVBackend` |
| бюджеты/лимиты | `Budget(max_runs, max_seconds, max_iterations, max_tool_calls)` |
| политика ошибок | fail-loud по умолчанию; `Runtime(isolate_errors=True, on_agent_error=…)` — частичный прогресс |
| per-request данные | `Runtime.arun(request={...})` → `inv.request` (без ручных ContextVar) |
| жизненный цикл ресурсов | `RuntimeResources.scope(factory)` / `async with` (loop-safe клиенты) |

## 10. Чеклист переезда

- [ ] Каждое промежуточное значение — **типизированный `Artifact`**, не dict/`TypedDict`.
- [ ] Каждая единица — `Step`, объявляющий `reads`/`produces`; ни один узел
      не зовёт другой напрямую.
- [ ] Право на запуск — guard (`return None`), а не порядок планирования.
- [ ] Id **стабильны и перевыводимы** (`f"answer:{qid}"`,
      `effects.create_once(...)`, `effects.create_once_from(...)`).
- [ ] Производные артефакты `link(...)` на входы (провенанс).
- [ ] Вызовы модели идут через `structured_llm`/`llm_reply` и возвращают `None`
      при сбое — вызывающий показывает честный фолбэк, не фейковый ответ.
- [ ] Для продакшн-прогонов задан `Budget`.
- [ ] Человеческие шаги возвращают `Ask`/`Resume`, не особый случай.
- [ ] Сессии — через `SessionStore`; ресурсы собираются на loop
      (`RuntimeResources.scope`).
- [ ] Трейсинг подключён (`Tracer(store=...)`), и `redactor=` задан, если данные
      чувствительны.

## 11. Грабли

- **`add_edge` нет.** Если хочется его добавить — ребро это `ProducedType`
  на нижестоящем агенте.
- **`effects`, а не `return patch`.** Пишите `effects.*` и возвращайте
  `None`; рантайм компилирует набор эффектов в один атомарный коммит (возврат
  `Patch` из `Step` — низкоуровневый escape hatch, не идиома).
- **Артефакты — не сообщения.** Вход модели собирается из `context.view(...)` /
  потреблённых артефактов, а не из свободного списка строк.
- **Детерминизм — это привычка.** Используйте стабильные id и держите
  таймстемпы/случайность вне того, что хешируете — тогда `context_hash` делает
  прогоны сравнимыми (`examples/fintech_audit`).

## 12. Куда смотреть дальше

- [Матрица портов](port-matrix.md) — канонический паттерн → пример reactifact.
- [Быстрый старт](quickstart.md) — типизированный LLM-шаг, tools, RAG и чат в несколько строк.
- [Семантика планировщика](scheduler-semantics.md) — контракт исполнения, на
  который вы переезжаете.
- [Паттерны](patterns.md) / [Рецепты](recipes.md) — переиспользуемые блоки.
