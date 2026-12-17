# Паттерны

Переиспользуемые паттерны, встречающиеся в примерах. Они не
абстрактны — каждый конкретно воплощён в `examples/`.

## TL;DR

| Делай | Не делай | Почему |
| --- | --- | --- |
| Пиши `effects.create/update/delete/link/upsert(...)`, возвращай `None` | Собирай `Patch` вручную в обычном шаге | Runtime компилирует один атомарный патч на шаг — ручная сборка это лазейка, а не дефолт |
| Оформляй допустимость через ранний `return None` | Полагайся на порядок планирования, чтобы пропустить неготовую работу | Допустимость — решение по состоянию, а не удачное стечение планирования (§69) |
| Используй стабильные id (`answer:{qid}`) или `effects.create_once(...)` | Выводи id из счётчика или таймстампа | Идемпотентные перезапуски — одно и то же событие дважды не должно дублировать состояние |
| Возвращай `None` при отсутствии модели / неудачном парсинге, показывай честный fallback | Подставляй «уверенно звучащий» канонический ответ при сбое LLM-вызова | Детерминированная работа остаётся детерминированной; сбой генерации должен быть виден, а не замаскирован |
| Держи `next_status`/скоринг чистыми функциями `(state) -> ...` | Подмешивай LLM-вызовы или побочные эффекты в `StatusMachine.next_status` | Чистые функции тестируются без runtime |
| Используй `Runtime(isolate_errors=True, on_agent_error=...)` только когда осознанно решил, что частичный прогресс приемлем | Ставь `isolate_errors` по умолчанию, чтобы заглушить исключения | По умолчанию — fail-loud (§69); изоляция ошибок — явное продуктовое решение, а не страховка |
| Записывай внешний side effect через `Act(...)`, а I/O делай в `Runtime(dispatcher=...)` | Отправляй письмо / дёргай webhook прямо в `run()` | Намерение — закоммиченное состояние: replay, retry и merge не могут пере-отправить его (§42) |

Каждая строка ссылается на полный паттерн ниже.

## Группы и приложения

`Group` — повседневная единица авторинга и единица планирования runtime:
именованный набор шагов с общим контрактом `consumes` и политикой
retry/timeout/fallback/priority.

```python
from reactifact import Application, RetryPolicy, RunConfig
from reactifact._step import Step
from reactifact._group import Group
from reactifact._pipeline import Pipeline

class Answerer(Step):
    async def run(self, question: Question) -> Answer:
        return Answer(text=question.text.upper())

QA = Pipeline(name="qa", seed_type=Question, answer_type=Answer)
QA.on(
    Question,
    Group(steps=[Answerer()]),
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)

app = QA.to_application(config=RunConfig(resources=resources))
result = app.run(Question(text="hello"))
```

- `Group(steps=[...])` владеет шагами и политикой и **сам** является
  единицей планирования. `Pipeline.mount` принимает его напрямую.
- Типизированные параметры шага описывают входы, `Step.produces` — выходы;
  `Annotated[Event, Select.after_delete(...)]` — event-only и не даёт данных артефакта.
- `Pipeline.groups` — проводка, которую запускает `Runtime`.
- `Application` + `RunConfig` владеют ресурсами/бюджетом/tracing и выполняют прогон.
- Group **не** является барьером исполнения: это именованная единица
  планирования, а не ограничение порядка. Runtime по-прежнему планирует по доступности артефактов.

## HITL: человек как полноправный участник

Человек — просто ещё одна реакция на контекст. Runtime представляет вопрос
артефактом `PendingQuestion`:

```python
class PendingQuestion(BaseModel):
    question: str
    kind: str = "general"          # например "clarify", "approval"
    notes: dict[str, Any] = {}     # маршрутизация ("какой агент спросил")
    resolution_schema: dict | None = None   # опциональная JSON Schema для формы
```

Шаг возвращает `Ask(...)`, а ответ приходит через `Resume(...)`
(инструкция, помечающая `PendingQuestion` отвеченным,
§60):

```python
from reactifact.interaction import Ask, Resume

return Ask("Утвердить смету?", kind="approval")
# ... web/UI видит ожидающий вопрос и показывает состояние «ожидание» ...
return Resume(question_artifact, "да")
```

Если UI нужен типизированный ответ, передай Pydantic-модель в `schema=` и
возобновляй моделью или mapping’ом — `resolution_data` хранит JSON-safe
значение, а `resolution` остаётся legacy-строкой:

```python
class RefundApproval(BaseModel):
    approved: bool
    note: str = ""

return Ask("Утвердить возврат?", kind="approve", schema=RefundApproval)
# ...
return Resume(question_artifact, RefundApproval(approved=True, note="ok"))
# или: return Resume(question_artifact, {"approved": True})
```

Читать обратно: `question.data.approved()` / `question.data.answer_text()`
(fallback на `resolution` сохраняет старый код рабочим).

Производящий агент видит ответ как новое событие (артефакт `PendingQuestion`
обновляется). Web-демо запрашивают `context.pending_questions()`, чтобы понять,
показывать ли состояние «ожидание».

Паттерн: **активировалась стадия → сразу спросить** (repair `ApprovalStage`
создаёт вопрос об одобрении в момент, когда становится активной, не дожидаясь
нового сообщения), затем **реагировать на ответ** следующим событием.

Для пересобираемого вопроса (`f"steer:{qid}:{round}"`, как в steering-вопросе
`medic-lab`) передайте `id=` в `Ask(...)`, чтобы гард
(`if context.get(id) is not None: return None`) не давал шагу спрашивать
снова, пока вопрос ещё не отвечен — тот же идиом идемпотентности, что и у
`effects.create_once`.

## Outbox: внешние side effects {: #outbox-side-effects }

Шаг никогда не должен сам выполнять внешний I/O — отправлять письмо,
дёргать webhook, деплоить. Он записывает **намерение**, а runtime выполняет его
один раз после коммита намерения:

![Outbox: шаг записывает PendingAction (без I/O), runtime коммитит его, и только после коммита dispatcher один раз вызывает внешний мир на стабильный id. Replay, retry и merge пересобирают состояние из цепочки коммитов и ничего не пересылают.](../img/outbox-flow.svg)

```python
from reactifact import Artifact, PendingAction, Application
from reactifact._step import Emit, Step
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact.interaction import Act


class Notify(Step):
    async def run(self, order: Artifact[Order]) -> tuple[Emit[Receipt], Act]:
        # стабильный ключ из содержания -> идемпотентные перезапуски и merge
        return (
            Emit(Receipt(order_id=order.data.id), id=f"receipt:{order.data.id}"),
            Act(
                "notify",
                key=f"notify:{order.data.id}:email",
                payload={"to": order.data.email, "order": order.data.id},
            ),
        )


async def dispatch(context: Context, action: Artifact[PendingAction]) -> None:
    if action.data.kind == "notify":
        await send_email(action.data.payload, idempotency_key=action.data.idempotency_key)


pipeline = Pipeline(seed_type=Order, answer_type=Receipt)
pipeline.on(Order, Notify(), name="notify")
app = pipeline.to_application(validate=False)
await app.runtime(ctx, dispatcher=dispatch).arun()
```

Runtime дренирует каждый закоммиченный, но ещё не отправленный `PendingAction`
после коммита поколения (и держит ход живым, пока outbox не пуст), помечая
каждый `dispatched` — или `failed` (и пробрасывая исключение), если диспетчер
упал. Диспетчер должен быть идемпотентен по `action.data.idempotency_key`,
потому что возобновление — at-least-once ([durability](durability.md)).

Почему это надёжно:

- **Replay** реконструирует состояние, не запуская runtime, поэтому никогда не
  пере-отправляет; CLI `replay` печатает счётчики `dispatched / pending /
  failed`.
- **Retry** пересобирает тот же id, поэтому `Act(...).apply()` возвращает `None` —
  второго намерения нет. Два produce в одной генерации (snapshot isolation)
  оба не видят намерения, но outbox дедуплицирует на drain.
- **Ветки**, независимо пришедшие к одному действию, делят id и merge'атся в
  одно намерение; сторона со статусом `dispatched` побеждает, какой бы из
  веток ни была цель merge, поэтому merge никогда не пере-отправляет уже
  отправленное. Расходящаяся payload под одним id поднимает `MergeConflict`.
- **Merge — чистое состояние**: он никогда не диспатчит. Вызовите
  `await runtime.flush_pending_actions()` после merge, если новый триггер не
  запустит runtime.
- **Эксплуатация**: фонового relay нет — следующий `arun()` дренирует outbox, а
  `flush_pending_actions()` дренирует его без поколения (вызывайте на старте и
  периодически своим таймером). Падающий диспетчер помечает действие `failed`
  (увеличивая `attempts`), вызывает `Runtime(on_dispatch_error=...)` и
  пробрасывает исключение; `retry_action(id)` возвращает его в очередь.
  Backoff/retry-политика — на стороне приложения или диспетчера.

## Инструментальные агенты: LLM + инструменты (блокирующий или HITL)

Для потоков «модель решает, какой инструмент вызвать» используйте встроенных
агентов:

```python
from reactifact.consume import Consume
from reactifact._group import HITLToolGroup

class OpsFlow(HITLToolGroup):
    name = "ops"
    system = "You run Kubernetes/GitLab/Ansible tasks."
    tools = [...]        # экземпляры FunctionTool
    max_steps = 8
    max_asks = 2
    steps = [BuildReport()]  # ваш шаг: типизированный ToolAnswer -> Report

pipeline.on(Project, OpsFlow())
```

- `ToolUseGroup` — блокирующий цикл: LLM отдаёт `tool_call`, runtime выполняет
  инструмент, наблюдение идёт в следующий шаг. Человека в цикле нет.
- `HITLToolGroup` — то же плюс модель может выдать `ask`: создаётся
  `PendingQuestion`, цикл останавливается, ответ человека возвращается как
  `Observation(source="user")`. Само *исполнение* инструмента также
  контролируется `ToolUseHITL`, поэтому рискованные команды ждут нажатия человека.

Пример `devops` — каноническая демонстрация `HITLToolGroup` (LLM-роутер инструментов +
одобрение мутаций K8s/GitLab/Ansible).

### Tool loop и post-processing

У tool-loop и шага, который превращает `ToolAnswer` в доменный артефакт, разные
wake-контракты. `follow_steps` делает этот split явным:

```python
from reactifact._step import Step
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact._group import ToolUseGroup


class Bridge(Step):
    produces = (Answer,)

    async def run(self, answer: Artifact[ToolAnswer]) -> Ensure[Answer]:
        return Ensure(Answer(text=answer.data.text), id=AnswerKey(answer.data.query_id))


pipeline.on(
    ResearchTurn,
    ToolUseGroup(
        name="kb_react",
        system=...,
        tools=[...],
        follow_steps=[Bridge()],
    ),
)
```

`ToolUseGroup` разворачивается в `kb_react:tool` (consume-ит `ResearchTurn`) и
`kb_react:finish` (consume-ит `ToolAnswer` с `agent="kb_react"`). Передайте
`finish_on=[...]`, если post-step нужен ещё и исходный trigger, и
`tool_on=[...]` для дополнительных контрактов tool-фазы.

Если нужен **один** агент, оставьте raw `ToolUse`:

```python
Group(
    steps=[ToolUse(...), Bridge()],
    on=[
        ResearchTurn,
        Select[ToolAnswer].by_field("agent", "kb_react"),
    ],
)
```

Split удобен, когда post-step нужен только `ToolAnswer`; явный `Group` — когда
нужны и trigger, и ответ в одном scheduling unit. `ToolUseGroup` принимает
`follow_steps=`, а не `steps=`; `name=` — display-label, а tool-шаг сохраняет
свой `tool_name`.

### Отложенные группы инструментов: много инструментов без нагрузки на контекст

Подключение нескольких MCP-серверов (или любого большого набора инструментов)
означает, что каждая схема иначе попадёт в system prompt на каждом шаге, хотя
большинство из них ни разу не вызовут. `DeferredToolGroup` держит инструменты
группы вне промпта — в компактном каталоге видны только имя, описание и
голые имена инструментов — пока LLM не запросит группу явно через встроенный
инструмент `load_tools`. `ToolUse`/`ToolUseGroup` это поддерживают; `ToolUseHITL`/
`HITLToolGroup` — пока нет (см. докстринг класса, почему):

```python
from reactifact.tools.use import DeferredToolGroup, ToolUse
from reactifact.mcp import mcp_stdio_tools

async def load_github_tools():
    async with mcp_stdio_tools("npx", ["-y", "@modelcontextprotocol/server-github"]) as tools:
        return tools

github_group = DeferredToolGroup(
    group_id="mcp:github",
    display_name="GitHub",
    description="Issues, PRs, repos, code search",
    tool_names=["create_issue", "search_repos", "create_pr"],
    loader=load_github_tools,
)

ToolUse(
    system="...",
    tools=[...],                          # всегда видимые инструменты
    deferred_tool_agents=[github_group],  # скрыты до запроса
)
```

`loader` выполняется не более одного раза на группу за один запуск `ToolUse`
— реальные инструменты группы (с полными схемами) присоединяются к обычному
списку инструментов на весь остаток этого запуска после загрузки.

## Структурный вывод: никогда не парсите сырой JSON сами

Runtime оборачивает один вызов LLM в схему `pydantic` с ретраями и терпимым
парсингом JSON:

Первый аргумент — `LLMProvider`, обычно инжектированный `llm: LLMProvider`; код, у которого есть только `Context`, передаёт `context.resources.llm`. Функции и методы провайдера используют одну и ту же parse/retry-политику.

```python
from reactifact.structured import StructuredLLM, structured_llm

# процедурный вариант:
body = await structured_llm(
    llm, schema=AnswerBody,
    system="You assemble coherent answers.",
    user=f"Question: {question}\nFacts: {facts}",
)

# переиспользуемый объектный вариант:
_extractor = StructuredLLM(ProjectInfo, system="Extract repair facts; unknown = null")
facts = await _extractor.call(llm, user=message_text)
```

Оба возвращают `None` при отсутствии модели или провале парсинга после ретраев —
и вызывающий обязан обработать `None` (см. фолбэки). Если нужно отличить
«провайдер не настроен» от «провайдер упал» (например, чтобы алертить на
реальный простой), не меняя саму обработку `None` — передайте `on_error`:

```python
def alert_if_down(reason: str, exc: Exception | None) -> None:
    if reason == "provider_error":
        logger.error("LLM outage: %r", exc)

body = await structured_llm(llm, schema=AnswerBody, user=text, on_error=alert_if_down)
```

Строки `system`/`user` собирайте через `PromptTemplate` (ядро): объявленные
переменные, `KeyError` при нехватке, поля атрибутов модели
(`template.render(topic=…, question=…)`) — без ручного `.format` в коде приложения.
Для переиспользуемой пары используйте `PromptPair(SYSTEM, USER).render(...)`:
его `.as_kwargs()` вместе с текстами передаёт и hash промпта.

Оборачивайте это в `Step`: вызовите `structured_llm`, затем верните модель или
`Ensure(..., id=...)`; входы и провенанс шаг записывает явно.

## Plan-and-execute: план, затем шаг за шагом

Для цели, которая раскладывается в упорядоченную последовательность зависимых
шагов, используйте рецепт `PlanExecute`. Он владеет порядком, гейтингом,
идемпотентным повторным входом и завершением; домен поставляет три хука:

```python
class MyPlan(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
    goal_type = Goal
    step_type = PlanStep
    result_type = StepResult
    final_type = FinalAnswer

    async def plan(self, context, goal): ...
    async def execute_step(self, context, step, history): ...
    async def finish(self, context, goal, results): ...


MyPlanPipeline = MyPlan().pipeline(seed_type=Goal)
```

`PlanExecute` выполняет ровно один шаг за поколение и перезапускается от
нового `StepResult`; последний результат запускает `finish`. Рабочие кейсы —
`tests/test_recipe_plan_execute.py`.

## Корреляция между типами артефактов

`Consume.condition` видит только один артефакт своего же типа — заглянуть в
экземпляр *другого* типа, чтобы решить, срабатывать ли, он не может. Реальные
случаи, которым это нужно («существуют `Report` и отвеченный `PendingQuestion`
для одного треда», «для этого треда ещё не заведён `HelpdeskTicket`»), раньше
приходилось ручками зашивать *внутрь* `run()` — ровно ту логику, которую
`consumes` и придуман убирать оттуда. `reactifact.consume.CorrelatedConsume`
(и две его фабрики под частные случаи) возвращает это на объявление класса:

```python
from reactifact.consume import AbsentConsume, JoinConsume

ApprovalGate = Group(
    steps=[RecordApproval()],
    name="approval_gate",
    on=[
        Select.join(
            Report, PendingQuestion,
            key=lambda d: d.thread_id,
            part_conditions={PendingQuestion: lambda d: d.answered},
        ),
    ],
)

TicketGate = Group(
    steps=[FileTicket()],
    name="ticket_gate",
    on=[
        Select[Report].absent(HelpdeskTicket, key=lambda d: d.thread_id),
    ],
)
```

`Select.join(*parts, key=...)` срабатывает, когда для одного ключа существуют
все перечисленные типы; `AbsentConsume(type, absent_type=..., key=...)`
срабатывает для `type`, только если для того же ключа ещё нет
`absent_type`. Обе — тонкие фабрики над `CorrelatedConsume(require=...,
forbid=...)` — берите `CorrelatedConsume` напрямую, когда нужно и то, и
другое сразу (требуемое присутствует **и** запрещённое отсутствует), что ни
одна из фабрик по отдельности не выразит без вложения одной в другую.
Шаг читает `inputs` так же, как читал бы смешанный список от
нескольких обычных `Consume` — без `isinstance`-сканирования внутри тела.

## Выбор одного из нескольких триггеров

У каждого шага свой контракт `consumes`, поэтому агенту с несколькими шагами не
нужен глобальный триггер: шаг, потребляющий `ResolvedDocuments`, просто не
запускается на событие `DecisionReply`.

```python
class FinalizeWithDocuments(Step):
    produces = (DraftAnswer,)

    async def run(self, docs: Artifact[ResolvedDocuments]) -> DraftAnswer:
        return DraftAnswer(query_id=docs.data.query_id, source="documents")


class DirectFinalize(Step):
    produces = (DraftAnswer,)

    async def run(self, reply: Artifact[DecisionReply]) -> DraftAnswer:
        return DraftAnswer(query_id=reply.data.query_id, source="direct")
```

Привяжите каждый шаг к своей группе:

```python
pipeline.on(ResolvedDocuments, FinalizeWithDocuments())
pipeline.on(DecisionReply, DirectFinalize())
```

Для условий используйте `Select[T].by_field(...)`/`.by_status(...)` в
`pipeline.on(...)`. Runtime пропускает шаг для событий вне контракта группы,
поэтому тело не нуждается в type guard. Исключение — DELETED-событие
для потребляемого типа: `trigger` там `None` (данных уже нет); используйте
`inv.event`/`event: Event`.

## Реакция на удаление

`Consume` по умолчанию слушает CREATED/UPDATED. Шаг, которому важно исчезновение
артефакта, явно включает тип события:

```python
from reactifact import Artifact, Context, Effects, Event
from reactifact._step import Select, Step

class ResetPlan(Step):
    produces = (Project,)

    async def run(
        self,
        context: Context,
        event: Event,
        effects: Effects,
    ) -> None:
        assert context.get(event.artifact_id) is None
        project = context.latest(Project)
        if project is not None:
            effects.update(project, plan=[], stage="plan")
```

Два правила для deletion-reactive шагов:

- **Триггерного артефакта нет** — данных уже нет. Принимайте `event: Event`
  (или `inv.event`), а не `Artifact[T]`; используйте `event.artifact_id` /
  `event.artifact_type`.
- Version store хранит историю: `ctx.get(id)` — `None`, а
  `ctx.version_history(id)` / `find_versions(...)` по-прежнему отдают прошлые
  версии.

Оговорка: сейчас `Context.delete()` эмитит только `ARTIFACT_DELETED` и **не**
помечает зависимые артефакты `STALE` (в отличие от `update()`). Если удаление
входа должно инвалидировать производные артефакты, либо обработайте это явным
deletion-reactive шагом, либо пометьте dependents stale сами. Считайте это
текущим контрактом удаления до появления delete→stale инвалидации в ядре.

## Чтение входа без пробуждения на нём

`pipeline.on(trigger, step)` объявляет реакцию шага; его типизированные
параметры — обычные reads. Повторяющийся случай: шаг должен запускаться при поступлении
`Question`, но ему также нужна `ConversationHistory` как вход — без
перезапуска на каждый артефакт истории:

```python
class Reply(Step):
    produces = (Answer,)

    async def run(
        self,
        question: Question,
        history: ConversationHistory,
    ) -> Answer:
        ...
```

`history` собирается, валидируется и попадает в provenance. `pipeline.on(...)`
решает, что будит группу и шаг; шаг с другим триггером живёт в отдельном
`pipeline.on(...)`. `triggers=` — по-прежнему инструмент полностью
императивного шага, который сам собирает `Patch`.

## Одна группа, несколько реакций {: #one-group-several-reactions }

У `Group` один wake-контракт, но её шаги не обязаны делить один триггер.
`StepReaction` связывает шаг с артефактами, которые будят его внутри группы:
группа просыпается на объединение, а каждый шаг выполняется, только когда
событие подходит под его `on=`:

```python
from reactifact._step import Select
from reactifact._group import Group, StepReaction

research = Group(
    steps=[
        StepReaction(
            scout,
            on=Select[ResearchTurn].by_fields(
                {"status": "researching", "domain": "rag"}
            ),
        ),
        StepReaction(verify, on=Evidence),
    ],
    name="research",
)
```

Если каждый шаг описан через `StepReaction`, а `on=` у группы не указан,
wake-контракт группы — объединение реакций, поэтому
`pipeline.mount(research)` работает. `group.step(step, on=...)` — та же
проводка в builder-форме:

```python
research = Group(name="research")
research.step(scout, on=ResearchTurn)
research.step(verify, on=Evidence)
```

Внутри группы реакция заменяет неявный gate шага по типизированным входам:
его типизированные параметры становятся чистыми reads (отсутствующий
обязательный вход — `MissingInputError`, а не тихий skip), а решает `on=`.
Сам шаг остаётся чистым, и один и тот же шаг можно положить в две группы с
разными реакциями.

При явном `Group.on=` каждый тип реакции должен в него входить: группа не
просыпается на событие, которого нет в её `on=`. `validate()` сообщает о шаге,
реакция которого никогда не сработает.

## Фильтрация входов условиями

Условие `Select`/`Consume` решает, **какие артефакты подходят**, а не запускать
ли шаг вообще. Оно нужно, когда тип входа слишком широкий и шаг должен видеть
только часть:

```python
# not-run: illustrative
from reactifact.selector import Condition
from reactifact._step import Select, step

active_policy = Condition.all_of(
    Condition.not_equals("status", "draft"),
    Condition.equals("kind", "policy"),
)

@step
async def answer(doc: Annotated[Doc, Select.where(active_policy)]) -> Answer:
    return Answer(text=doc.text)
```

Для одного равенства хватает коротких форм:
`Annotated[Doc, Select.by_field("kind", "policy")]` / `Annotated[Doc, Select.by_status("ready")]` или
`Annotated[Doc, Select...]` на типизированном параметре. `Consume.by_field` /
`Consume.by_status` применяют то же условие к контракту пробуждения.

Зачем условие вместо `if` внутри `run()`:

- рантайм собирает только подходящие артефакты, и тело шага не занимается
  фильтрацией и проверками атрибутов;
- пробуждающий `Consume` не срабатывает на нерелевантные значения;
- контракты и UI могут показать условие (`select.describe().condition`), а не
  непрозрачную lambda.

`Condition` — опциональное дерево (`equals`, `not_equals`, `in_`, `not_in`,
`exists`, `all_of`, `any_of`, `not_`); `Condition.predicate(fn, label=...)`
оборачивает callable-исключение. `Guard` — другое: он решает, запускать ли шаг
вообще, вокруг разрешения входов (`Guard.idempotent`, `Guard.field`), тогда как
условие решает, какие входы подходят.

## Keyed-ресурсы и typed DI

Параметр обычного класса инжектится по типу. Этого достаточно, когда тип
уникален; `ResourceKey` в `Annotated[T, KEY]` нужен, когда:

- один тип зарегистрирован дважды (primary/archive, два store);
- у значения нет удобного инжектируемого типа (`list[...]`, callable, скаляр,
  протокол без конкретной реализации).

Для дублей конкретных классов/контейнеров обычно короче `NewType`-бренд:
`Providers = NewType("Providers", list[DocumentProvider])`.

```python
# not-run: illustrative
from collections.abc import Callable
from typing import Annotated

from reactifact import ResourceKey

PRIMARY = ResourceKey[TokenBudget]("primary")
ARCHIVE = ResourceKey[TokenBudget]("archive")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")
FORMAT = ResourceKey[Callable[[str], str]]("format")

Primary = Annotated[TokenBudget, PRIMARY]
Providers = Annotated[list[DocumentProvider], PROVIDERS]
Formatter = Annotated[Callable[[str], str], FORMAT]

async def run(
    self,
    primary: Primary,
    providers: Providers,
    formatter: Formatter,
) -> ...:
    ...
```

Type-based injection остаётся дефолтом (`clock: Clock`). Keyed-аннотация —
только явный override; параметр является ресурсом, а не артефактом, поэтому не
попадает в reads, контракты или JSON schema тула.

Если шагу нужно несколько keyed-значений в одном теле, инжектируйте
`RuntimeResources`:

```python
async def run(self, resources: RuntimeResources) -> ...:
    primary = resources.require(PRIMARY)
    providers = resources.require(PROVIDERS)
```

Регистрация — один раз:

```python
resources.register(PRIMARY, TokenBudget("primary", 1000))
resources.register(ARCHIVE, TokenBudget("archive", 50))
resources.register(PROVIDERS, [StaticProvider(...), ...])
resources.register(FORMAT, format_brief)
```

Alias'ы `Annotated[...]` в модуле сокращают сигнатуры. Alias остаётся исходным
типом; если два ресурса одного типа должны быть статически невзаимозаменяемы,
дайте ролям разные `Protocol`/`NewType` типы или используйте typed bundle
(см. injection reference).

## Дебаунс fan-out

Шаг fan-out, создающий несколько артефактов одного типа в одном коммите
(пять `Evidence` из одного шага поиска), порождает по одному событию на
каждый. Агент, подписанный на этот тип, по умолчанию запускается на каждое
событие — пять раз на один батч. `Consume(..., debounce=True)` схлопывает
события одного поколения для этого `Consume` в один запуск:

```python
pipeline.on(Select[Evidence].debounce(), collect)
```

Единственный запуск читает `inputs` (собранные заново из `Context`), а не
`event` — это как раз та информация «что именно изменилось», которую
дебаунс отбрасывает, так что дебаунсящий шаг не должен опираться на
`event` ни для чего, кроме факта «что-то изменилось». Дебаунс завязан на
конкретный `Consume`, а не на весь агент: агент со смесью дебаунсящих и
обычных `Consume` схлопывает события только для дебаунсящего типа.
Схлопнутый запуск также корректно стоит **один** пункт бюджета
`Budget(max_runs=...)`, а не по одному на каждое схлопнутое событие.

## Фолбэки: честная деградация

Детерминированная работа остаётся детерминированной; генеративная деградирует
*честно*:

1. Если **модель не настроена** — используйте детерминированный вариант
   (заготовленные варианты, фолбэк-планы): демо-режим без ключа.
2. Если **модель вернула ничего полезного** — НЕ подменяйте канонные ответы;
   сообщите о сбое открыто: *«Не удалось подобрать варианты…»*.

Пример `repair` реализует оба пути в `_make_design_options`: `fallback_options`
только когда `context.resources.llm is None`, иначе — явное сообщение о сбое.

## Модель изменений и отката («изменить → пересобрать»)

Длинные многоэтапные диалоги иногда должны *откатываться*. Пример `repair`
моделирует это так: разобрать запрос на изменение → определить самую раннюю
затронутую стадию → детерминированно сбросить всё ниже по потоку:

```python
target = rollback_target(changed)      # "plan" | "estimate" | …
updates = _downstream_resets(target)   # чистит design_options/plan/estimate
updates |= {"stage": target, "info": new_info, "handled_msg": ""}
```

Сброс `handled_msg` переустанавливает стадии, чтобы пересборка реально
запустилась. Это ручной близнец `StatusMachine` — для потоков, где откат — часть
продукта, а не жизненного цикла.

## Бюджет и справедливость

`Budget` ограничивает запуск:

```python
from reactifact import Application
app = Application(
    PIPELINE,
    config=RunConfig(budget=Budget(max_runs=200), max_concurrency=2),
)
await app.run(seed)          # or app.run_context(ctx) for prepared inputs
```

- `max_runs`, `max_iterations`, `max_seconds`, лимиты вызовов инструментов — runtime
  останавливается и сообщает `RunOutcome` (`completed` | `budget_exhausted` | …)
  вместе с `RunStats`.
- `Group.concurrency_limit` (у LLM-agent'ов по умолчанию ниже) + глобальный
  `max_concurrency` runtime держат лимиты провайдеров: демо `medic-lab` — лаборатория
  гипотез с лимитом LLM = 2 внутри глобального лимита 6.
- По умолчанию исключение одного agent'а пробрасывается из `arun()`/`astream()`
  и останавливает весь запуск (§69 — падать громко, не молчать). Изолировать
  его можно через `Runtime(isolate_errors=True, on_agent_error=...)`: такой
  агент не даёт патча в этом поколении, остальные агенты всё равно
  продвигаются, а сбой трейсится (`AgentSpan.error`) и считается
  (`RunStats.errors`), а не прячется.

## Память чата через сессии

Состояние живёт в контексте, поэтому *память чата — это просто состояние*. Между
запросами:

```python
store = SessionStore(FileKVBackend("sessions"))
session = await store.open(session_id, resources=resources)
# ...создать UserMsg, astream, await session.save()
```

`store.open` восстанавливает контекст из последнего чекпоинта; фоновый агент
(`Consume`/триггер) может ужимать историю, обновлять указатель `handled_msg` и
закрывать зависшие вопросы. Web-демо несут этот паттерн дословно.

## Машины состояний для длинных жизненных циклов

См. [recipes](recipes.md). Правило выбора паттерна:

| Ситуация | Подход |
| --- | --- |
| Артефакт проходит фазовые состояния | `StatusMachine` + шаг верификации |
| Потоку нужно *откатываться* на правках пользователя | гард стадии + `_downstream_resets` |
| Исследовать и сравнивать альтернативные состояния | `branch()` + `merge()` (§39-§40) |
| «Который из этих выбрала модель?» | парсинг как в `PickStage` + гард |

## Детерминизм как привычка

- **Контракт шага**: пишите `effects.create/update/delete/link/upsert(...)` и
  возвращайте `None`; рантайм компилирует слот в один атомарный патч (§24).
  `Patch` — транспорт, в обычном шаге его почти не печатают.
- Право на запуск — гард, а не удачный порядок планировщика (`return None` рано).
- Предпочитайте стабильные id (`answer:{qid}`, `ref:{sid}:{owner}`) →
  идемпотентные повторы. `effects.create_once(Model(...), id=...)`
  сворачивает гард «уже сделано» прямо в вызов — `None` в ответ значит
  пропустить, а не собирать гард руками перед каждым `create`.
- Чистые функции решений (`next_status`) тестируются без runtime.
- У каждого LLM-вызова — структурная схема, бюджет ретраев и путь `None`.