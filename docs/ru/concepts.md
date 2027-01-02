# Концепции

Актуальный обзор строительных блоков reactifact. Архитектура и правила участия
описаны в [constitution.md](../constitution.md); принятые решения собраны в
[Architecture decisions](../decisions/README.md).

## 1. Context

`Context` — версионируемое рабочее состояние: типизированные артефакты, их
история (коммиты/патчи) и провенанс-связи. `Context.resources` несёт то, что *не
является состоянием*: провайдеры, источники, клиенты, authz, метрики, бюджеты.

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import FileSystemSource

ctx = Context(
    resources=RuntimeResources(
        sources={"docs": FileSystemSource("./docs")},
    )
)
```

| Возможность | Назначение |
| --- | --- |
| `get` / `latest` / `list_artifacts` | запрос текущего типизированного состояния |
| `related(artifact_id, relation)` | проход по графу провенанса |
| `pending_questions` / `resume` | HITL-состояние |
| `announce(message, kind=…)` | эфемерное событие прогресса для UI |
| `create / update / delete` | низкоуровневое изменение (обычные ноды возвращают изменения) |
| `diff / checkout / branch / merge` | история, откат, ветвление, слияние |

## 2. Artifact

`Artifact` — неизменяемый handle `(id, version, data, content_hash, …)`, где
`data` — модель `pydantic`. Каждая ревизия хранится в artifact store контекста;
изменение означает новую версию.

```python
from pydantic import BaseModel


class Evidence(BaseModel):
    query_id: str
    source: str
    text: str
    score: float
```

Правила:

- У артефакта стабильный `id`. Предпочитайте детерминированные id
  (`answer:{query_id}`, `ref:{stable_id}:{owner}`) для идемпотентности и связей.
- `query_id` — соглашение об owner-ключе одного workflow-хода.
- Никогда не мутируйте `artifact.data`; возвращайте новую модель/`Artifact`/
  `Updated` из Flow-ноды.

## 3. Возвращаемые изменения, Effects и Patch

Обычная поверхность — **возвращаемое значение** Flow-ноды: модель Pydantic,
`Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, `Outbox` или их
список/кортеж. Runtime компилирует изменение в один атомарный `Patch`.

```python
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Artifact[Question], evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

`Effects` остаётся низкоуровневым escape hatch для пакетных/условных записей,
когда внутри ноды нужен handle до коммита:

```python
# not-run: illustrative
from reactifact import Effects


async def run(context, effects: Effects) -> None:
    answer = effects.create(Answer(query_id=qid, text=text), id="answer:q1")
    answer.link("supported_by", evidence_id)
    effects.update(some_artifact, status="answered")
```

Скомпилированные операции (`reactifact.patches`):

| Операция | Смысл |
| --- | --- |
| `Create` | добавить/обновить артефакт (явный id => refresh) |
| `Update` | новая ревизия существующего артефакта |
| `Delete` | удалить артефакт + создать `Deletion` marker |
| `Link` / `Unlink` | добавить/убрать провенанс-связь |

Параллельные ноды пишут в отдельные effect-слоты; runtime коммитит один патч
на ноду/генерацию, сохраняя атомарность и события.

HITL: верните `Human[AnswerModel](question, kind=...)`; runtime создаст
`PendingQuestion` и после resume запишет `AnswerModel`-артефакт.

## 4. Flow (типизированные порты и ноды)

**`Flow`** — единственный объект авторинга. Он владеет входами, нодами,
портами, join'ами и терминалами:

```python
from reactifact import Flow

flow = Flow("repair")
message = flow.input(UserMsg)
collect = flow.node(collect_fn, inputs={"message": message}, name="collect")
plan = flow.node(plan_fn, inputs={"project": collect}, name="plan")
flow.output(plan)
```

- `flow.input(Model)` объявляет внешний входной порт.
- `flow.node(fn, inputs={...}, name=...)` монтирует sync/async callable и
  возвращает `NodeHandle`; аннотация возврата — его выходной контракт.
- Порт — контракт пробуждения: `.created` (по умолчанию), `.updated`,
  `.changed`, `.deleted`, а также `.where(pred)`, `.debounce()`, `.readonly()`,
  `.subclasses()`.
- `node.case(Model)` выбирает вариант union-результата.
- `flow.chain(source, f1, f2, ...)` — sugar для линейной проводки: единственный
  совместимый несвязанный параметр шага связывается с предыдущим выходом; если
  шагу нужны дополнительные входы или опции, передайте готовый
  `flow.node(..., inputs={...})` handle. Неоднозначное или отсутствующее
  совпадение параметров даёт `TypeError`, а связи остаются обычной реактивной
  проводкой по `created`.
- `flow.fanout(source, f1, f2, ...)` монтирует независимых потребителей одного
  source (возвращает handles по порядку); готовый `flow.node(...)` handle может
  нести дополнительные входы/опции, а параметры привязываются по каждой ветке.
  `stage.fanout` делает то же внутри стадии.
  Аналоги `Command(goto)` / `Send` / возврата в стадию — в
  [Управлении потоком](control-flow.md).
- `flow.any_of(a, b)` просыпается на альтернативы; `flow.join(a, b, key=...)` —
  один раз, когда для ключа есть все типы. В join каждый тип артефакта
  указывается один раз; если в рантайме два артефакта одного типа с разными id
  делят ключ, дефолтный `on_duplicate="error"` бросает `AmbiguousJoinError`
  (`LatestBy(...)` или селектор — только явный opt-in, когда приоритет —
  бизнес-правило). Ошибка содержит кандидатов с версиями/хешами, node/event/
  run/generation и `context_sha256`; abort происходит до commit/consume,
  поэтому тот же `Context`/session можно повторить с селектором. Replay-handle
  проверяется через `verify_replay_state(error, context)`: несовпадение
  `context_sha256` бросает `ReplayStateMismatch`, в `drift` которого есть
  пропавшие, изменённые (версия/хеш содержимого) и новые подходящие кандидаты.
  `allow_drift=True` требует `reason` (и опционально `actor`) и помечает
  результат как `fresh_after_drift`; перед повтором вызовите
  `record_replay_provenance(context, drift)`, чтобы `AuditReport.replays`
  отличал настоящий replay от fresh run с принятым drift.
- `flow.stage(name, reopen=..., wake=...)` открывает именованную фазу исполнения;
  объявляйте её ноды через возвращённый stage (`with flow.stage("collect") as s:
  s.node(...)`) или передавайте stage в рецепты. Stages компилируются в
  `StagedSchedule`.
- `flow.output(port)` помечает терминалы; `flow.compile(config=...)` валидирует
  и возвращает `Application`; `flow.run(seed)` запускает свежий контекст.
- Нода принимает типизированные артефактные параметры (`T`, `Artifact[T]`,
  `list[T]`, `list[Artifact[T]]`, `T | None`), инжектируемые ресурсы или
  `Context`, если телу реально нужен запрос к контексту/announce.

Провенанс по умолчанию — `DERIVED_FROM` от trigger/gating-входов; передайте
`provenance=None` или верните `Linked(...)` для явных связей.

## 5. Рецепты и композиция

Типовые формы упакованы в builder-функции, монтируемые на Flow:

```python
from reactifact.recipes import add_router, add_status_transition, llm_step

answer = llm_step(flow, source=question, output=Answer, system="Answer briefly.")
task = add_router(flow, MyRouter(), source=request, name="router")
status = add_status_transition(
    flow,
    source=job.changed,
    next_status=lambda state: "done" if state.any(Answer) else None,
    terminal={"done"},
)
```

Другие builder'ы покрывают память (`add_window_summarizer`,
`add_window_pruner`, `add_rolling_digest_summarizer`), контекст разговора
(`add_turn_context`), поиск/материализацию (`add_search_sources`,
`add_materialize_doc`), cleanup (`add_cleanup_plan`, `add_scoped_cleanup`,
`add_keyed_cleanup`), seed (`add_seed_request`, `add_seed_identity`), approval
(`add_approval_interpreter`, `add_approval_clarifier`, `add_approval_gate`),
plan/execute (`add_plan_execute`), reflection (`add_reflection_loop`),
tool-агентов (`create_tool_agent`), `map_reduce`, `swarm` и core `reactifact.tools.ToolLoop`.

## 6. Провенанс

Каждый производный артефакт ссылается на то, что его произвело. Runtime
автоматически записывает reads/writes; явные связи задаются `Linked(...)` или
`relation=` у рецепта:

```text
Answer ──supported_by──► Claim ──derived_from──► Evidence ──extracted_from──► Doc
```

Core-связи живут в `RelationName` (`SUPPORTED_BY`, `DERIVED_FROM`,
`CALCULATED_FROM`, ...). Прикладные рёбра регистрируются через
`register_relation("refund_of", include_in_audit=True) -> RelationSpec`;
handle `RelationSpec` принимается везде, где пишется связь, хранится как строка
имени, а зарегистрированные связи с `include_in_audit=True` по умолчанию
обходятся `build_report()`. Незарегистрированные имена связей дают warning в
`flow.validate()` (`unregistered_relation`) и записываются как trace decisions
для динамических ссылок; чтение старых сохранённых контекстов остаётся
толерантным.

Зачем это нужно:

- **Объяснимость** — «покажи источники» это запрос к графу, а не память модели.
- **Оценка** — детерминированные eval-метрики обходят провенанс структурно.
- **Аудит/replay** — трейсы и коммиты фиксируют, кто что читал и писал.

## Сопутствующие куски

- **`Budget` / `RunOutcome` / `RunStats`** — лимиты runs, итераций, секунд,
  tool calls, токенов и стоимости; стоимость требует инжектированного `pricer`.
- **`Event` / `EventType`** — события изменений, двигающие расписание;
  `announce` даёт UI progress-события, не коммитящиеся как артефакты.
- **`Session` / `SessionStore`** — долговечный контекст чата между запросами;
  `Context.compact(...)` ограничивает историю.
- **`Application`** — из `flow.compile(...)`; владеет run/stream/chat/http/
  daemon/MCP транспортами и жизненным циклом ресурсов.
- **`RunConfig`** — ресурсы, бюджет, tracer/traces, параллельность, lifespan.

## Какой API использовать?

Лестница: начинайте сверху и спускайтесь только при необходимости.

| Нужно | Используйте |
| --- | --- |
| Одно типизированное преобразование | `flow.node(fn, inputs={"x": port})` с возвратом модели/`Artifact`/`Linked` |
| Линейная цепочка A -> B -> C | `flow.chain(source, f1, f2, ...)` (авто-привязка совместимого несвязанного входа шага; `stage.chain(...)` внутри стадии) |
| Параллельные ветки от одного source | `flow.fanout(source, f1, f2, ...)` / `stage.fanout(...)` (упорядоченные handles, авто-привязка; дальше `join`/`any_of`) |
| Ветвление union-результата | `node.case(Model)` |
| Fan-in any-of / all-of | `flow.any_of(...)` / `flow.join(..., key=...)` |
| Lifecycle/фильтр/debounce/read-only/подклассы | порт `.changed` / `.where` / `.debounce` / `.readonly` / `.subclasses` |
| Типовой паттерн (память, RAG, approval, plan, reflection, tools) | builder из `reactifact.recipes` |
| Низкоуровневые пакетные записи/запросы | `Context`/`Effects` внутри ноды, как явный escape hatch |
| Сохраняемый диалог | `flow.compile(...).chat(...)` + `SessionStore` |
| Тестирование | `ScenarioLab(flow.compile(validate=False))` + `FakeLLM`/`ReplayLLM` |

### Потоки

| Нужно | Используйте |
| --- | --- |
| Канонический chat UI | `ChatEvent` из `Chat.stream()` / `create_chat_router` |
| Live UI / token deltas | `RunEvent` из `Runtime.astream_events(stream_mode=...)` |
| Простой CLI/статус | `ProgressEvent` / `context.announce(...)` |

### Персистентность и память

| Нужно | Используйте |
| --- | --- |
| Продолжить диалог | `SessionStore` + `session_id` |
| Ограничить/суммаризировать транскрипт | `ChatMemory` / `add_window_pruner` / `add_rolling_digest_summarizer` |
| Помнить факты между сессиями | `MemoryStore` |
| Откат/ветвление состояния | checkpoints `Context` / `context.branch()` + `merge()` |

### Владение ресурсами

`RuntimeResources.aclose()` закрывает `llm` и `embedder`, плюс типизированные
ресурсы с `owned=True` в обратном порядке регистрации; owned-клиенты могут иметь
async `aclose()` или sync `close()`. Остальные ресурсы (sources, общие клиенты,
stores, pools) принадлежат приложению и закрываются в lifespan. Callable
`RunConfig.resources` владеет каждым созданным инстансом и закрывает его после
scope; `Chat` делает это на каждый ход.
