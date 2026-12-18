# Переезд с LangGraph / CrewAI / LlamaIndex / обычного Python

Переезжать целиком не нужно. Рекомендованный путь — **перенести один кусок,
держать его рядом со старым кодом и расти оттуда**: reactifact — библиотека и
композируется с тем, что уже работает. [Матрица портов](port-matrix.md)
сопоставляет паттерны с примерами.

Если унести одну мысль:

> **Состояние первично, исполнение производно.** Вместо рисования рёбер вы
> объявляете типизированные артефакты, входные/выходные порты и callable'ы нод;
> runtime решает, что запускать, по изменениям состояния.

Если вы обновляете сам reactifact, см. [гайд миграции 0.40](migration-0.40.md) и
[release notes](release.md).

## 1. Карта понятий

| У вас (LangGraph / LangChain / CrewAI / LlamaIndex) | reactifact |
| --- | --- |
| node + `add_edge` / conditional edges | нода `Flow` + typed-порт; маршрут — union `node.case(Model)` или `add_router` |
| общий `TypedDict`/dict state, мутируемый узлами | типизированные версионируемые `Artifact` в `Context` |
| reducer (`Annotated[list, add]`) | возвращаемые модели/`Artifact`/`Linked`/`Updated` → один атомарный патч |
| checkpointer / thread state | `Context` (git-подобный), `SessionStore`, `context.branch()`/`merge()` |
| `interrupt()` / `Command(resume=…)` | `Human[T]` → `PendingQuestion`, resume через `ctx.resume(question_id, ...)` |
| subgraph / вложенный агент | `AgentAsTool` (изолированный вложенный runtime) или `context.branch()` |
| conditional router / supervisor | `node.case(Model)` / `flow.any_of` / `flow.join`, или `add_router` / `add_approval_gate` |
| RAG-цепочка | `Source` + `add_search_sources` + `add_materialize_doc` + `llm_step`/structured-нода |
| tool loop (`create_react_agent`) | `create_tool_agent` (blocking/HITL) или `run_tool_loop` внутри ноды |
| `MemorySaver` + summary | артефакты сообщений + `add_window_pruner` / `add_rolling_digest_summarizer` / `ChatMemory` |
| callbacks / LangSmith / Langfuse | нативные трейсы (`reactifact.tracing`) + `redactor=`, экспорт в Langfuse/OTLP/Postgres |

## 2. Перенос одной ноды (до → после)

```python
# раньше: мутация общего state dict
def classify(state):
    return {"route": "billing" if "invoice" in state["text"] else "general"}

def answer(state):
    return {"reply": llm(state["text"], route=state["route"])}

graph.add_edge(START, "classify")
graph.add_edge("classify", "answer")
```

В reactifact рёбра — это типизированные порты; вторая нода запускается, потому
что первая вернула `Route`:

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked


class Question(BaseModel):
    text: str


class Route(BaseModel):
    query_id: str
    kind: str


class Reply(BaseModel):
    text: str


def classify(question: Artifact[Question]) -> Route:
    kind = "billing" if "invoice" in question.data.text.lower() else "general"
    return Route(query_id=question.id, kind=kind)


def answer(route: Artifact[Route]) -> Linked[Artifact[Reply]]:
    return Linked(
        Artifact(Reply(text=f"{route.data.kind}: …"), id=f"reply:{route.id}"),
        links=(("derived_from", route),),
    )


flow = Flow("support")
question = flow.input(Question)
routed = flow.node(classify, inputs={"question": question}, name="classify")
out = flow.node(answer, inputs={"route": routed}, name="answer")
flow.output(out)
```

Главная работа при переезде:

- **Право на запуск — решение состояния.** Старый граф говорил «answer после
  classify»; здесь `answer` запускается, потому что существует `Route`. Если нода
  должна условно пропустить работу, она возвращает `None`.
- **Стабильные id.** `f"reply:{route.id}"` делает retry идемпотентным. Проверяйте
  `context.get(id)` перед созданием, если нода может запускаться повторно.

## 3. State dict → артефакты

```python
# раньше: один растущий dict
state["facts"].append({"text": "...", "source": url})

# теперь: типизированные артефакты + провенанс
from reactifact import Artifact, Linked

fact = Linked(
    Artifact(Fact(text="...", source=url)),
    links=(("extracted_from", doc),),
)
```

Ничего не мутируется на месте: update — новая версия, поэтому
`context.diff(v1, v2)` реален, а провенанс (`supported_by`/`derived_from`/…) —
тот граф, которым пользуется runtime. См. `changed_fields` / `downstream_fields`.

## 4. Checkpointing, потоки, time-travel

- Диалоги — `SessionStore(FileKVBackend(...))` + `Chat`.
- Ветвление — `context.branch()`, разные Flow на ветках, `merge()` с
  `MergeConflict` при конфликте артефактов.
- Воспроизведение — `reactifact.replay` / `replay_context`; отпечаток —
  `reactifact.audit.context_hash`.

## 5. Interrupt → HITL

```python
# в typed Flow-ноде
from pydantic import BaseModel
from reactifact import Human


class Approval(BaseModel):
    approved: bool


def ask(report: Report) -> Human[Approval]:
    return Human("Approve the refund?", kind="approve")


# из HTTP-хендлера / CLI
ctx.resume(question.id, {"approved": True})
```

Ожидающий вопрос — артефакт; tool-агенты с `hitl=True` и
`@tool(destructive=True)` используют тот же путь approval.

## 6. RAG-цепочка → источники

```python
from reactifact import Flow
from reactifact.recipes import add_materialize_doc, add_search_sources

flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(flow, source=question, owner_id="q1", limit=5)
docs = add_materialize_doc(flow, source=refs, doc_type=Doc)
```

Starter app (`examples/starter_app/agents/rag.py`) собирает это typed Flow-нодами;
`examples/knowledge` показывает полный retrieval/evidence/answer. Поиск — это
capability `Source`; замена источника или `IndexSource` не переписывает граф.

## 7. Tool-циклы

- Reactive агент с typed output: `create_tool_agent(..., finish=build_answer,
  hitl=True/False)` (`examples/devops`).
- OpenAI-native `tools`/`tool_calls`: `reactifact.tools.native` или
  `recipes.run_tool_loop` внутри ноды (bounded, parallel, mandatory-tool aware).
- Бюджеты и честные сбои: `Budget(max_runs=…, max_tool_calls=…)`; ноды
  возвращают `None` вместо выдумки.

## 8. Не обязательно «всё или ничего» (интероп)

- **Зовите reactifact из узла.** Соберите `Context`, запустите
  скомпилированный Flow, верните результат — переносите по одной
  аудируемой/вычисляющей ноде за раз.
- **Отдайте reactifact как MCP.** `app.as_tool(...)` оборачивает `Application`
  в `Tool`; `create_mcp_server([app.as_tool()], name="my-app")` отдаёт его любому
  MCP-клиенту, не трогая существующую оркестрацию.
- **Сосуществуйте по задаче.** Оставьте оркестрацию там, где она работает;
  применяйте reactifact там, где важны провенанс, детерминизм и аудит.

## 9. Ops-отображение

| Задача | reactifact |
| --- | --- |
| трейсинг | `Tracer(store=TraceStore(...))`, `LangfuseTracer`, `OTLPTracer`, `PostgresStore`; очистка `RuntimeResources(redactor=…)` |
| сессии | `SessionStore` поверх `FileKVBackend`/`SQLiteKVBackend`/`PostgreSQLKVBackend` |
| бюджеты/лимиты | `Budget(max_runs, max_seconds, max_iterations, max_tool_calls, max_tokens, max_cost)` |
| ошибки | fail-loud по умолчанию; `RunConfig(isolate_errors=True, on_agent_error=…)` — частичный прогресс |
| per-request данные | `Runtime.arun(request={...})` / `Chat.invoke(..., request=...)` |
| жизненный цикл ресурсов | `RuntimeResources.scope(factory)` / `async with` app lifespan |

## 10. Чеклист переезда

- [ ] Каждое промежуточное значение — **типизированный артефакт**, не dict/`TypedDict`.
- [ ] Каждое преобразование — typed Flow-нода; ноды не вызывают друг друга напрямую.
- [ ] Готовность — порт/join или `return None`, а не неявный порядок расписания.
- [ ] Id стабильные и выводимые (`f"answer:{qid}"`, `Artifact(..., id=...)`).
- [ ] Производные артефакты ссылаются на входы (`Linked(...)` или `provenance=`).
- [ ] LLM-вызовы идут через `llm_step`/`structured_llm`/`llm_reply`; при сбое —
      `None` и честный fallback.
- [ ] Для production задан `Budget`.
- [ ] Human-шаги возвращают `Human[T]`, отвечаются через `ctx.resume`.
- [ ] Сессии — `SessionStore`; ресурсы — per-loop/lifespan.
- [ ] Трейсинг включён (`Tracer(store=...)`), `redactor=` задан для чувствительных данных.

## 11. Подводные камни

- **Нет `add_edge`.** Ребро — типизированный порт или `node.case(Model)`.
- **Возвращайте изменения, не мутируйте.** Модель/`Artifact`/`Linked`/`Updated`/
  `Deleted`; `Context`/`Effects` — только документированные escape hatch'и.
- **Артефакты — не сообщения.** Вход модели собирайте из типизированных
  продуктов/`Transcript`, а не из свободного списка строк.
- **Детерминизм — привычка.** Стабильные id, сортировка коллекций, без времени в
  content hash; тогда `context_hash` делает прогоны сравнимыми.

## 12. Куда дальше

- [Матрица портов](port-matrix.md)
- [Quickstart](quickstart.md)
- [Паттерны](patterns.md) / [Рецепты](recipes.md)
- [Семантика планировщика](scheduler-semantics.md)
