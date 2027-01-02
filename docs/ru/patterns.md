# Паттерны

Переиспользуемые паттерны из примеров. Все используют typed `Flow`-порты/ноды и
builder'ы рецептов; внутренние runtime-классы в коде приложения не нужны.

## TL;DR

| Делайте | Не делайте | Почему |
| --- | --- | --- |
| Возвращайте модель/`Artifact`/`Linked`/`Updated`/`Deleted` | Мутируйте `artifact.data` или собирайте `Patch` вручную | Runtime компилирует один атомарный патч на ноду |
| Фильтруйте портом `.where(...)` / `node.case(Model)` / `flow.join` | Полагайтесь на порядок расписания | Готовность — объявленные данные, а не везение |
| Стабильные id (`answer:{qid}`) + guard `context.get(id)` | Id из счётчиков/времени | Идемпотентный retry не плодит дубли |
| Возвращайте `None`/честный fallback при сбое LLM | Подставляйте уверенный вымышленный ответ | Детерминизм остаётся детерминизмом, сбой виден |
| Держите `next_status`/скоринг чистыми `(state) -> ...` | Смешивайте side effects в переходы | Чистые функции тестируются без runtime |
| `Outbox(...)` для внешних side effects | Шлите email/webhook внутри ноды | Намерение — закоммиченное состояние; replay/retry/merge не шлют дважды |
| `context: Context`/`Effects` только как escape hatch | Тащите полный контекст в каждую ноду | Typed-порты делают контракт видимым и тестируемым |

## Ноды, порты и приложения

`Flow` — единица композиции; `Application` владеет ресурсами/бюджетом/трейсингом.

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig
from reactifact.policy import RetryPolicy


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(
    answer,
    inputs={"question": question},
    name="answer",
    retry=RetryPolicy(max_attempts=2),
    timeout=30,
)
flow.output(out)
app = flow.compile(config=RunConfig(traces=True))
result = app.run(Question(text="hello"))
```

- Нода Flow — типизированный callable; аннотация возврата — выходной контракт.
- Для простой линейной цепочки используйте `flow.chain(source, f1, f2, ...)`;
  совместимый несвязанный вход каждого шага подключается к предыдущему выходу
  (готовый `flow.node(..., inputs={...})` handle — для доп. входов/опций).
- Для нескольких независимых потребителей одного source используйте
  `flow.fanout(source, f1, f2, ...)`: он привязывает каждую ветку и возвращает
  handles по порядку для `flow.join(...)`/`flow.any_of(...)`.
- Порт решает, *когда* нода проснётся (`.created`/`.updated`/`.changed`/
  `.deleted`, `.where`, `.debounce`, `.readonly`, `.subclasses`).
- Параметр ноды решает, *что* она прочитает (`T`, `Artifact[T]`, `list[T]`,
  `T | None`, `Context`, инжектированные ресурсы).
- `Application`/`RunConfig` владеют ресурсами, бюджетом, трейсингом и транспортами.

## Предзарегистрированные ожидания артефактов

Привяжите типизированные `Expectation` к ноде; они проверяются после возврата
ноды и до коммита патча. `ExpectationOp` и `ExpectationAction` — enum'ы, а не
строковые флаги. В Python-коде `artifact_type=` принимает класс Pydantic-модели
(предпочтительно) или строку; `ExpectationManifest`/receipts хранят
отображаемое имя плюс канонический `artifact_type_id`
(`reactifact.types.type_id_of(model)` — зарегистрированный стабильный `type_id`
или qualified name) и матчатся по `Artifact.data_type`. Legacy-ожидания только
со строковым именем сохраняют поведение матчинга/digest'ов 0.46, а
`register(Model, type_id=..., aliases=[...])` сохраняет receipts стабильными
при переименовании/переносе модели:

```python
# not-run: illustrative — Question/Answer — модели выше
from reactifact import Expectation, ExpectationAction, ExpectationOp

out = flow.node(
    answer,
    inputs={"question": question},
    name="answer",
    expectations=[
        Expectation(
            id="non-empty-answer",
            artifact_type=Answer,
            field="text",
            op=ExpectationOp.MATCHES,
            value=r"\S",
            description="ответ не должен быть пустым",
        )
    ],
    on_expectation_violation=ExpectationAction.BLOCK,
)
```

`BLOCK` бросает `ExpectationViolation` до коммита; `FLAG` записывает
типизированный артефакт `ExpectationResult` (с `artifact_id`) и trace-decision
`expectation_failed`, не роняя run — удобно для пост-фактум анализа.
`QUARANTINE` коммитит созданный артефакт с типизированным `QuarantineMarker`
(никогда не retroactive undo); `ExpectationGuardrail` композирует ожидание с
`GuardrailPolicy`.

`flow.expectation_manifest()` возвращает content-addressed
`ExpectationManifest`; runtime кладёт его в Context до первого хода, а
`AuditReport` отдаёт `expectation_manifests` / `expectation_results`, так что
receipt можно сверить с обязательством, зафиксированным до исполнения.

### Агрегатные ожидания и безопасность потребителей

`AggregateExpectation` охватывает несколько артефактов одного типа (например,
все `MessageGrade` перед вердиктом), а `ExpectationRegistry` фиксирует именованные
определения по `(id, version)`:

```python
# not-run: illustrative — Grade/Answer — ваши модели
from reactifact import AggregateExpectation, AggregateOp, ExpectationOp

flow.node(
    verdict,
    inputs={"question": question},
    name="verdict",
    aggregate_expectations=[
        AggregateExpectation(
            id="all-grades-present",
            artifact_type="MessageGrade",
            aggregate=AggregateOp.COUNT,
            op=ExpectationOp.GE,
            value=2,
        )
    ],
)
```

Потребитель типа, созданного `FLAG`-ожиданием, должен читать
`ExpectationResult` (подтвердить отклонение) либо быть покрыт явным
`ExpectationWaiver`, добавленным через `flow.waive_expectation(expectation_id,
consumer, reason=..., actor=..., expires_at=... | indefinite=True)`. Waivers —
append-only записи, видимые в `flow.describe()`, validation reports и trace
decisions (`expectation_waived` / `expectation_waiver_expired`); истёкший waiver
снова включает диагностику как `waiver_expired`. Per-expectation
`severity="warning"|"error"`, опциональный `warn_until` и `owner` управляют тем,
когда consumer gate становится ошибкой. После наступления `warn_until`
`flow.validate()` выдаёт `expectation_stage_promoted` как warning-level notice
даже при отсутствии нарушений (эффективный gate остаётся `error`). Явный
`flow.acknowledge_stage_promotion(...)` добавляет scoped
`ExpectationStageAck` (привязанный к config digest ожидания и `warn_until`, с
reason/actor и `expires_at` или явным `indefinite=True`), который подавляет
только этот notice; изменение конфига или expiry возвращают его, а ack никогда
не понижает gate. `flow.describe()` показывает стадии ожиданий и
подтверждения.

Повторные self-renewal waiver'ов управляются `ExpectationWaiverPolicy` на flow
(`Flow(..., waiver_policy=...)`). Последовательные продления одним и тем же
`actor` увеличивают счётчик для пары `(expectation_id, consumer)`; достижение
`max_self_renewals` даёт `waiver_self_renewal_repeated` (по умолчанию warning).
Другой `actor` сбрасывает счётчик. Если задан `require_distinct_after=N`, то
следующее продление тем же `actor` после N последовательных self-renewal
бросает `WaiverPolicyViolation` с
`reason_code="waiver_distinct_approver_required"`; validation также сообщает
этот код ошибкой для такой цепочки. Пороги, счётчики и нарушения политики видны
в `flow.describe()`, Expectations dashboard на `/contracts` и JSON validation/
receipt.

```python
# not-run: illustrative
flow.waive_expectation(
    "positive-amount",
    "receive",
    reason="legacy reply path is audited downstream",
    actor="team:payments",
    indefinite=True,
)
```

### Карантин и taint

С `on_expectation_violation=ExpectationAction.QUARANTINE` созданный артефакт
коммитится с `QuarantineMarker`. Потребители включают это явно через
`quarantine_policy="skip"` (не запускаться на помеченных входах) или
`"propagate"` (помечать выходы, производные от помеченного входа); значение по
умолчанию `"ignore"` сохраняет observe-only поведение.
`quarantine_markers(context, artifact_id)` и `is_quarantined` смотрят маркеры;
`record_quarantine_compensation` записывает явное компенсирующее действие новым
артефактом, а не притворяется отменой исходного коммита.

`quarantine_queue(context, include_propagated=True)` возвращает маркеры, ещё
ожидающие явного disposition; `record_quarantine_disposition(context,
marker_id, disposition="acknowledged"|"compensated"|"released"|"expired",
actor=..., reason=...)` добавляет запись resolution'а (legacy compensation тоже
считается resolved). `QuarantineDispositionKind` и `QuarantineQueueStatus` —
`StrEnum`; `QuarantineMarker.owner` прокидывает `Expectation.owner` в
propagated/aggregate маркеры, а `quarantine_queue_entries(...)` возвращает
типизированные строки очереди с `owner`, `status`, `age_ms` и disposition.
Автоматического TTL у quarantine нет: payload остаётся обычным состоянием
`Context` до app cleanup или явного retention:

```python
# not-run: illustrative
from reactifact import QuarantineRetentionPolicy, prune_quarantine

policy = QuarantineRetentionPolicy(
    max_age_days=30,
    unresolved="refuse",   # по умолчанию: unclaimed payload отклоняется, не стирается
    keep_markers=True,     # маркеры-аудит остаются после стирания payload
)
report = prune_quarantine(context, policy=policy, now=now, dry_run=True)
applied = prune_quarantine(context, policy=policy, now=now, dry_run=False)
```

`prune_quarantine` — детерминированный admin-хелпер (явный `now` и digest;
никогда не запускается сам в reactive-цикле). Он стирает payload через
`Context.erase(..., reason="quarantine-retention")`, оставляя content-free
`Tombstone`, а маркеры/disposition-записи по умолчанию сохраняются. Дефолт
`unresolved="refuse"` фиксирует отказы (также `protected_ids`,
`missing_payload` и группы `blocked_by_unresolved`); `unresolved="expire"`
позволяет старым unclaimed payload истечь и пишет disposition `expired`.
Context сохраняет вызывающий; forks/external copies остаются его
ответственностью.

Операторская поверхность: trace-хранилища проецируют записи markers/disposition
в review-очередь quarantine. В существующем `/hitl` (HITL inbox) есть вкладка
**Quarantine queue** (`/hitl?tab=quarantine`, alias `/quarantine`) с фильтрами
owner/status/age/session и формой disposition через `GET /api/quarantine` и
`POST /api/quarantine/disposition`. `reactifact quarantine <traces.db>` отдаёт ту
же очередь таблицей/JSON, поддерживает `--disposition --marker ... --actor ...
--reason ...` и CI-гейт `--fail-on-open`. Disposition из dashboard/CLI
обновляет review-проекцию trace-store; `record_quarantine_disposition(...)`
остаётся каноническим helper'ом для in-process `Context`.

## HITL: человек — полноценный участник

Пауза для человека — артефакт (`PendingQuestion`). Верните `Human[AnswerModel]`
из ноды для типизированного ответа через `ctx.resume(question_id, value)`; для
free-text хода `Chat` используйте `PendingQuestion` + `add_approval_interpreter`.

```python
from pydantic import BaseModel
from reactifact import Flow, Human


class Report(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool
    note: str = ""


def ask(report: Report) -> Human[Approval]:
    return Human("Approve the deployment?", kind="approve")


flow = Flow("approval")
report = flow.input(Report)
question = flow.node(ask, inputs={"report": report}, name="ask")
decision = question.case(Approval)
flow.output(decision)
```

- `Human[Approval]` создаёт типизированную схему; после resume runtime пишет
  `Approval`-артефакт.
- `context.pending_questions()` показывает waiting-состояние для UI.
- Для повторно выводимого вопроса передайте явный `id=`; guard
  `context.get(id) is not None` предотвратит дубли.
- `add_approval_gate` / `add_approval_interpreter` / `add_approval_clarifier`
  упаковывают типовой approval-цикл.

## Outbox: внешние side effects

Не выполняйте внешний I/O внутри ноды. Верните `Outbox(payload,
idempotency_key=...)`; runtime коммитит `PendingAction`, а настроенный dispatcher
отправляет его один раз после коммита.

```python
from pydantic import BaseModel
from reactifact import (
    Artifact,
    Context,
    DispatchOutcome,
    Flow,
    Outbox,
    PendingAction,
)


class Order(BaseModel):
    order_id: str
    email: str


class Receipt(BaseModel):
    order_id: str


class Notify(BaseModel):
    order_id: str
    email: str


def notify(order: Artifact[Order]) -> tuple[Artifact[Receipt], Outbox[Notify]]:
    oid = order.data.order_id
    return (
        Artifact(Receipt(order_id=oid), id=f"receipt:{oid}"),
        Outbox(
            Notify(order_id=oid, email=order.data.email),
            idempotency_key=f"notify:{oid}:email",
        ),
    )


async def dispatch(
    context: Context, action: Artifact[PendingAction]
) -> DispatchOutcome | None:
    if action.data.kind == "notify":
        try:
            receipt = await send_email(
                action.data.payload, key=action.data.idempotency_key
            )
        except ProviderRejected as exc:  # доказано: эффект не применён
            return DispatchOutcome.failed(str(exc))
        except TimeoutError as exc:  # неизвестно: могли применить
            return DispatchOutcome.unknown(str(exc))
        return DispatchOutcome.delivered(receipt=receipt)
    return None


flow = Flow("notify")
order = flow.input(Order)
flow.node(notify, inputs={"order": order}, name="notify")
ctx = Context()
runtime = flow.compile(validate=False).runtime(ctx, dispatcher=dispatch)
```

Replay читает записанные actions без повторной отправки; retry/merge
дедуплицируют по `idempotency_key`. Dispatcher возвращает
`None`/`DispatchOutcome.delivered(...)`, `DispatchOutcome.failed(...)` для
доказанного отсутствия эффекта или `DispatchOutcome.unknown(...)`, когда
внешний исход неопределён; неклассифицированное исключение трактуется как
`unknown`. `unknown`-действия не дренируются и не ретраятся автоматически и
требуют `context.resolve_action(...)`, а доказанно `failed` действие можно
вернуть через `context.retry_action(id)`. Оба сохраняют исходный ключ и
`receipt`. Merge — чистое состояние; вызывайте `flush_pending_actions()` после
merge при необходимости.

Для бизнес-критичных внешних эффектов оберните dispatcher в
`reactifact.recipes.LedgerOutboxDispatcher(ledger, dispatch)` — важный, но
опциональный компаньон, который записывает бизнес-ключевой intent, attempts
(включая `unknown`) и receipts в `EffectLedger`/`PostgresEffectLedger` и
пропускает повторно доставленные действия, чей ledger-intent уже succeeded.
Core-outbox его не требует; см. [Рецепты](recipes.md).

## Агенты с инструментами

`create_tool_agent` — reactive tool-loop с типизированным выходным портом:

```python
# not-run: illustrative
from reactifact import Flow, tool
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


@tool
async def lookup(query: str) -> str:
    """Search the knowledge base."""
    return search_index(query)


async def build_answer(answer: ToolAnswer) -> Answer:
    return Answer(text=answer.text)


flow = Flow("research")
question = flow.input(Question)
answer = create_tool_agent(
    flow,
    name="researcher",
    source=question,
    output=Answer,
    system="Use lookup before answering.",
    tools=[lookup],
    finish=build_answer,
    max_steps=6,
)
flow.output(answer)
```

- Blocking (`hitl=False`) исключает destructive-инструменты; HITL (`hitl=True`)
  разрешает уточнения и запрос подтверждения для `destructive=True`
  (`PendingQuestion(kind="approve")`).
- `finish` — typed Flow-нода `{name}:finish`; `finish=None` возвращает порт
  `ToolAnswer` напрямую.
- Для простого цикла внутри ноды используйте `ToolLoop` из `reactifact.tools`
  (параллельные вызовы, mandatory tools, observations, budget).

## Structured output

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import Flow
from reactifact.recipes import llm_step


class Sentiment(BaseModel):
    label: str


flow = Flow("classify")
question = flow.input(Question)
sentiment = llm_step(
    flow,
    source=question,
    output=Sentiment,
    system="Classify sentiment as positive or negative.",
    prompt=lambda q: q.text,
    name="classify",
)
```

`llm_step`/`structured_llm` терпимо парсят JSON, ретраят на ошибках
parse/validation и возвращают `None` без провайдера/при сбое. Добавьте
`validate=` или детерминированный fallback в кастомной ноде.

## Plan-and-execute

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.recipes import PlanExecute, add_plan_execute

flow = Flow("plan-execute")
goal = flow.input(Goal)
final = add_plan_execute(flow, MyPlan(), source=goal)
flow.output(final)
```

Хуки домена: `plan`, `execute_step`, `finish`; рецепт владеет порядком,
идемпотентным повтором и детекцией завершения. Шаги/результаты скоупятся
`goal_field`, финал связан `supported_by` с каждым результатом.

## Корреляция разных типов артефактов

`flow.join` — типизированный all-of барьер для одного ключа:

```python
# not-run: illustrative
report, approval = flow.join(
    report_port,
    approval_port.where(lambda a: a.approved),
    key=lambda item: item.thread_id,
)
```

Нода просыпается, когда для ключа есть артефакты всех типов, и получает их как
типизированные параметры. `flow.any_of(a, b)` — OR-альтернатива;
`node.case(Model)` — эксклюзивная ветка union.

## Реакция на удаления

Верните `Deleted(target, reason=...)` из ноды. Свяжите `.deleted`-порт с нодой,
принимающей `DeletionEvent[T]`; payload несёт только identity/version/reason.

```python
# not-run: illustrative
from reactifact import DeletionEvent


def on_deleted(event: DeletionEvent[Scratch]) -> AuditNote:
    return AuditNote(artifact_id=event.artifact_id, reason=event.reason)
```

Cleanup-builder'ы (`add_scoped_cleanup`, `add_keyed_cleanup`,
`add_cleanup_plan`, `add_ephemeral_cleanup`) упаковывают удаление scratch при
появлении терминального артефакта.

## Чтение без пробуждения

`port.readonly()` — вход, который разрешается, когда другая порт разбудил ноду,
но не вызывает лишний запуск. `.debounce()` — когда fan-out создаёт много
артефактов одного типа за генерацию, а нода должна запуститься один раз; читайте
их через `list[Artifact[T]]` или `context.list_artifacts(T)`.

```python
# not-run: illustrative
answer = flow.node(
    compose,
    inputs={
        "question": question.readonly(),
        "evidence": evidence.changed.debounce(),
    },
    name="answer",
)
```

## Фильтрация входов условиями

Условия ставятся на порт (wake + read) или на типизированный параметр:

```python
# not-run: illustrative
ready = report.updated.where(lambda r: r.status == "ready" and r.reviewer)
```

Если условие динамическое, нода может принять `list[Artifact[T]]` и отфильтровать
в Python; статические условия лучше держать в `.where`, чтобы контракты и трейсы
показывали причину пропуска.

## Keyed resources и typed DI

Регистрируйте сервисы на `RuntimeResources`, аннотируйте параметры нод/инструментов
по типу. `Injected[T]` — для pydantic/dataclass-зависимостей или `NewType`-ключей;
`ResourceKey` в `Annotated[T, KEY]` — для дубликатов, списков, callable/скаляров.

```python
# not-run: illustrative
from typing import Annotated
from reactifact import ResourceKey, RuntimeResources


PRIMARY = ResourceKey[Store]("primary")
resources = RuntimeResources()
resources.register(Store, Store("primary.db"))


async def read_item(item_id: str, store: Annotated[Store, PRIMARY]) -> Item:
    return await store.get(item_id)
```

Отсутствующий обязательный сервис даёт `MissingResourceError`; `T | None` —
явная опциональная зависимость.

## Fallbacks и честная деградация

Возвращайте `None`, когда нет честного результата; детерминированные fallback'и
держите в Python. Для сбоев LLM используйте structured parse + `fallback=`
callback или детерминированную ноду.

## Модель "изменить → пересобрать"

Хелперы `changed_fields`, `earliest_stage`, `downstream_fields` вычисляют, какие
нижестоящие стадии сбросить при изменении upstream-артефакта. Используйте их в
ноде, возвращающей `Updated`/`Deleted` для затронутых артефактов; статусы держите
чистыми через `add_status_transition`.

## Бюджет и справедливость

`RunConfig(budget=Budget(max_runs=..., max_seconds=..., max_tool_calls=...,
max_tokens=..., max_cost=...))` ограничивает Flow; стоимость требует `pricer`.
Runtime останавливает следующую ноду после превышения.
`Runtime(isolate_errors=True, on_agent_error=...)` — явное продуктовое решение,
не дефолт.

## Память чата и сессии

`ChatMemory` на chat-фасаде (`keep`, `summarize`, `compact_commits`).
Типизированные low-level builder'ы: `add_window_summarizer`, `add_window_pruner`,
`add_rolling_digest_summarizer`; контекст разговора — `add_turn_context` +
`TurnContext`.

## Машины статусов для долгих lifecycle

`add_status_transition(flow, source=..., next_status=state -> str | None,
terminal=...)` владеет детерминированным lifecycle. `StatusState` даёт `status`,
`all(T)`, `any(T)`, `latest(T)` в owner-key; `on_transition` объявляет прогресс.
Verify держите в отдельной ноде, реагирующей на смену статуса.

## Детерминизм как привычка

- Расчёты в Python; LLM только судит/формулирует.
- Стабильные id и content-derived ключи; без времени/случайности в хешах.
- Сортируйте коллекции, если порядок влияет на вывод.
- Тестируйте `FakeLLM`/`ReplayLLM` + `ScenarioLab`; проверяйте артефакты, путь и
  провенанс, а не только строки ответа.
