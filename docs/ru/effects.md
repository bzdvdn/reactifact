# Контракт ноды и изменения (§24)

> Нода Flow описывает изменение **возвращаемым типизированным результатом**;
> runtime компилирует его в один атомарный патч. `Effects` — низкоуровневый
> escape hatch, когда телу ноды нужны пакетные/условные записи или handle до
> коммита. Почти никакой прикладной код не собирает `Patch` вручную.

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked, SUPPORTED_BY


class Document(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(
    doc: Artifact[Document],
    evidence: Evidence,
) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=doc.data.text), id=f"answer:{doc.id}"),
        links=((SUPPORTED_BY, evidence),),
    )


flow = Flow("qa")
doc = flow.input(Document)
evidence = flow.node(extract_evidence, inputs={"doc": doc}, name="evidence")
out = flow.node(
    answer,
    inputs={"doc": doc.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(out)
```

## Возвращаемые изменения

| Возврат | Эффект |
| --- | --- |
| `Answer(...)` | создать артефакт; `provenance=` ноды связывает входы |
| `Artifact(Answer(...), id=...)` | явный стабильный id; тот же id обновляет артефакт |
| `Linked(value, links=((relation, target),))` | создать + явный провенанс |
| `Updated(data, id=..., expected_version=...)` | оптимистичное обновление существующего артефакта |
| `Deleted(target, reason=...)` | удалить + `Deletion` marker |
| `Human[Approval](...)` | HITL `PendingQuestion`; ответ мостится в `Approval` |
| `Outbox(payload, idempotency_key=...)` | поставить `PendingAction` для dispatcher |
| `tuple[...]` / `list[...]` | несколько выходов из одного запуска |
| `None` | нет изменений в этом запуске |

`flow.node(..., provenance=...)` по умолчанию даёт `DERIVED_FROM` от
trigger/gating-входов. Передайте `provenance=None`, если нода возвращает `Linked`
с явными рёбрами, или имя отношения/`True`.

## Идемпотентность

Для повторно выводимой работы используйте стабильный id и проверку контекста:

```python
# not-run: illustrative
async def answer(context, question: Artifact[Question]) -> Artifact[Answer] | None:
    artifact_id = f"answer:{question.id}"
    if context.get(artifact_id) is not None:
        return None
    return Artifact(Answer(text=question.data.text), id=artifact_id)
```

`ArtifactKey` упаковывает схему id для записи, guard'а и cleanup
(`ArtifactKey(Answer, prefix="answer", field="query_id")`). `Updated(...,
expected_version=...)` включает оптимистичную конкуренцию (`ArtifactConflict`
вместо молчаливой перезаписи).

## Низкоуровневый `Effects`

Если телу ноды нужны императивные записи (пакет/условия или handle до коммита),
возьмите `context: Context` и используйте слот эффектов через
`current_effects()` (или инжектированный `Effects` в low-level интеграциях):

```python
# not-run: illustrative
from reactifact.effects import current_effects

effects = current_effects()
handle = effects.create(Answer(text="..."), id="answer:q1")
if handle is not None:
    handle.link("supported_by", evidence_id)
effects.update(existing_artifact, status="answered")
effects.delete(scratch_artifact)
```

Методы: `create`, `create_once`, `create_once_from`, `upsert`, `update`,
`delete`, `link`, `unlink`. `create` возвращает `Handle`, валидный как цель
ссылки до коммита. `Effects` пишет в тот же атомарный патч, что и возвраты;
параллельные ноды не видят записи друг друга, а неудачная попытка отбрасывается
целиком.

## HITL

Верните `Human[AnswerModel](question, kind="approve", id=...)`. Runtime создаёт
`PendingQuestion` со схемой из `AnswerModel`; после
`ctx.resume(question_id, answer)` записывается `AnswerModel`-артефакт и
нижестоящие порты продолжают. `context.pending_questions()` показывает ожидающие
вопросы. Для валидации ответа из формы/API до resume используйте
`validate_answer(question.resolution_schema, answer)` (или
`Chat.respond(...)` / `POST /api/chat/answer`).

## Внешние side effects

Не шлите email/webhook внутри ноды. Верните
`Outbox(payload, kind=..., idempotency_key=...)`. Runtime коммитит
`PendingAction` под `action:{idempotency_key}`, а настроенный dispatcher выполняет
его один раз после коммита; replay читает записанные действия без повторной
отправки, merge дедуплицирует по ключу.

## Patch и Effects

| Слой | Что это | Кто пишет |
| --- | --- | --- |
| **Node** | typed callable: читает порты → возвращает изменение | приложение (вы) |
| **Effects** | императивный слот изменений запуска ноды | вы, только как escape hatch |
| **Patch** | скомпилированные операции `Create`/`Update`/`Delete`/`Link`, применяемые атомарно | runtime |

Скомпилированные операции: `Create`, `Update`, `Delete`, `Link`, `Unlink`.
Ничего не применяется до возврата ноды — атомарность структурная.

## Провенанс — это запрос

Явные связи — из `Linked(...)` или `effects.link(...)`; автоматические — из
`flow.node(..., provenance=DERIVED_FROM)` (по умолчанию). Читаются через
`context.related(artifact_id, relation)`, `context.sources(artifact)` и
`context.why(artifact)`.

```python
from reactifact import CALCULATED_FROM
```

Используйте `SUPPORTED_BY` для ответов/утверждений,
`CALCULATED_FROM`/`DERIVED_FROM` для производных данных. Импортируйте константы
отношений из `reactifact`, не пишите строки в прикладном коде.

Кастомные связи регистрируются явно и получают типизированный handle:

```python
from reactifact import register_relation

REFUND_OF = register_relation(
    "refund_of",
    description="refund decision derived from an order",
    include_in_audit=True,
)
```

`register_relation` возвращает `RelationSpec` (сериализуется как строка имени;
`RelationRef = RelationName | RelationSpec | str`). `Linked.links`,
`flow.node(provenance=...)`, `Context.link`, `Effects.link`, `Patch.link` и
`relation=` у рецептов принимают его, а сохранённое состояние/сессии по-прежнему
хранят строки. Некорректные имена отклоняются; кастомные имена — lower
snake_case. Незарегистрированные строковые связи дают warning
`unregistered_relation` в `flow.validate()` (ошибку при `compile(strict=True)`)
и trace decision `unregistered_relation` для динамических `Linked`-ссылок, а
старые сохранённые контексты остаются читаемыми. `build_report()` по умолчанию
обходит core `DEFAULT_RELATIONS` плюс зарегистрированные specs с
`include_in_audit=True`; передайте `relations=[...]` для переопределения или
`include_in_audit=False` для не-провенансных связей, которые не нужны в
receipts.
