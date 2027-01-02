# Cookbook

Короткие рецепты по задачам. Каждый пункт говорит, что запустить, что скопировать
и где смотреть полную справку. Все команды работают офлайн, если не настроен
LLM-провайдер.

## Первый Flow за 30 секунд

```bash
pip install reactifact
reactifact demo
reactifact new agent my-agent
cd my-agent && uv sync
uv run reactifact run main:flow "hello"
uv run reactifact trace
```

Дальше — [Quickstart](quickstart.md) и [Концепции](concepts.md). Минимальный
типизированный Flow:

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
```

## Типизированный LLM-шаг

Используйте `llm_step` / `structured_llm`, когда модель возвращает схему и
нужен провалидированный артефакт; `FakeLLM` и `ReplayLLM` позволяют тестировать
flow без ключа. См. [Quickstart §0](quickstart.md)
и [Провайдеры](providers.md).

## Tool-calling агент с approval

```bash
uv run python -m examples.support.web          # браузерный чат + /traces + /contracts
uv run python -m examples.support.main         # CLI-проход
```

Flow считает возврат в Python, ждёт типизированный approval-вопрос и
возобновляет тот же run следующим сообщением чата. См. [Паттерны](patterns.md),
[Quickstart §1](quickstart.md) и
[`examples/support`](https://github.com/bzdvdn/reactifact/tree/master/examples/support).

## Retrieval по документации

```bash
uv run python -m examples.knowledge_formats
```

Для небольшого офлайн-корпуса `add_search_sources` + `add_materialize_doc` дают
ранжированные source refs с цитатами; полный ingestion pipeline — в
[Базе знаний](knowledge.md) и [Quickstart §2](quickstart.md).

## Trace → regression-сценарий

```bash
uv run python -m examples.tour.main --scene scenario
reactifact scenario --from-trace traces.db --run-id <run-id> --output scenario.json
```

`TraceScenario` извлекает внешние seed'ы из записанного трейса, поддерживает
`redact_fields` / `max_string_chars`, экспортирует `written_types` и проверяет
новый запуск по записи. См. [Тестирование](testing.md) и [Replay](replay.md).

## Аудит вычисленного ответа

```bash
uv run python -m examples.fintech_audit.main --brief
uv run python -m examples.reliability_proof
```

`build_report` обходит связи `supported_by` / `calculated_from` и отдаёт
Markdown/JSON receipt с `context_sha256`; повторный запуск даёт тот же хеш.
См. [Replay](replay.md), [Observability](observability.md) и
[карту claim → тест](claims.md).

## Контракты, expectations и quarantine

```bash
uv run python -m examples.support.quarantine
uv run python -m examples.tour.main --scene quarantine
```

Прикрепите `Expectation` к `flow.node(..., expectations=[...],
on_expectation_violation=ExpectationAction.QUARANTINE)`; маркеры смотрятся в
`/hitl?tab=quarantine`, `GET /api/quarantine` или `reactifact quarantine`.
См. [Паттерны §Quarantine](patterns.md) и
[Тестирование](testing.md).

## Форк checkpoint'а и diff альтернатив

```bash
uv run python -m examples.fork_and_diff
```

Пример один раз выполняет `draft -> review`, форкает состояние после `draft`
с двумя разными `Style`-артефактами и структурно diff'ит результаты. Общий
draft-префикс не выполняется заново и не делает повторного вызова модели.
См. [Ветвление и merge](branching.md) и [Replay](replay.md).

## FastAPI + observability + Postgres

```python
from fastapi import FastAPI
from reactifact.web import create_observability_router

app = FastAPI()
app.include_router(
    create_observability_router(
        traces=trace_store,
        contracts=flow,
        metrics=metrics,
        prefix="/ops",
        dependencies=[Depends(auth)],
    )
)
```

Используйте `app.chat(...)`, `app.http()` или `create_observability_router`;
см. [Observability](observability.md), [Chat](chat.md) и
[`examples/support/web.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/support/web.py).

## Переход с LangGraph

`Command(goto)`, `Send`, interrupts, checkpoints и обратные рёбра отображаются
на typed unions, `flow.fanout`, `list[Artifact[T]]` / `map_reduce`, `Human` /
`PendingQuestion`, `Context` и `flow.stage(..., reopen=True)`. Полная таблица и
проверенные сниппеты — в [Управлении потоком](control-flow.md).
