# Тестирование агентских Flow

`reactifact.testing` — поведенческий harness: **посейте артефакты, запустите
скомпилированный Flow, проверьте, что произошло**. `ScenarioLab` работает с
`FakeLLM`/`ReplayLLM` и даёт точные детерминированные трейсы для CI.

## Сценарий

```python
from pydantic import BaseModel
from reactifact import Flow
from reactifact.testing import ScenarioLab


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(out)
app = flow.compile(validate=False)

lab = ScenarioLab(app)
result = lab.run_sync(Question(text="what's the refund policy?"))

result.artifacts(Answer).exists()
result.artifacts(Answer).contains("REFUND")
result.path.contains("answer")
result.path.exact_sequence("answer")
result.errors.none()
```

На каждый `run()` создаётся свежий `Context`/runtime, поэтому faults и
recorder'ы не протекают между запусками. `run(...)`/`turn(...)` — async;
`run_sync(...)`/`turn_sync(...)` — для обычных pytest-тестов.

`ScriptedLLM`/`QueueLLM` задают ответы провайдера (JSON или raw OpenAI bodies):

```python
# not-run: illustrative
from reactifact.testing import ScriptedLLM

llm = ScriptedLLM(
    [
        {"choices": [{"message": {"tool_calls": [...]}}]},
        {"choices": [{"message": {"content": "done"}}]},
    ],
    raw=True,
)
```

## Группы проверок

| Группа | Что проверяет |
| --- | --- |
| `result.artifacts(T)` | `exists`, `none`, `count`, `contains`, `matches`, `equals(**fields)`, `field_in`, `linked(relation, T)` |
| `result.relations` | рёбра провенанса: `has`/`none`/`count`/`outgoing`/`incoming` |
| `result.tools` | вызовы инструментов: `called`, `never_called`, `called_times`, `called_with`, `called_any`, `call_order` |
| `result.path` | путь выполнения нод: `contains`, `not_contains`, `sequence`, `exact_sequence`, `any_of`, `times` |
| `result.llm` | `calls`, `prompt_tokens`, `completion_tokens`, `tokens`, `max_calls`, `max_tokens`, `by_agent` |
| `result.operations` | операции knowledge: `all`, `called`, `never_called`, `count`, `with_attr` |
| `result.errors` | изолированные ошибки: `none`, `count`, `expected(agent)` |
| `result.events` | события `context.announce()`: `contains`, `messages`, `count`, `min_count` |

Ошибки поднимают `AssertionFailure` с наблюдёнными данными; `result.explain()`
печатает артефакты, связи, путь, tool/LLM-вызовы и ошибки.

### Live-события

`ScenarioLab(app, on_event=callback)` получает `ScenarioEvent` во время запуска:
`turn_start`, `agent_start`, `agent_end`, `agent_retry`, `tool_end`, `turn_end`.
`event.agent` — имя исполненной ноды/группы Flow; ошибки видны сразу.

```python
# not-run: illustrative
from reactifact.testing import ScenarioEvent


def show(event: ScenarioEvent) -> None:
    if event.error:
        print(event.render())


lab = ScenarioLab(app, on_event=show)
```

### Проверки провенанса

```python
answer = result.artifacts(Answer).exists()
result.artifacts(Answer).linked("supported_by", Evidence)
result.relations.has(source=answer.id, relation="supported_by")
result.relations.none(relation="contradicted_by")
```

## Многоходовые сценарии

`lab.scenario()` переиспользует один `Context` между `.turn()`:

```python
# not-run: illustrative
convo = lab.scenario()
await convo.turn(UserMsg(text="here are my requirements"))
await convo.turn(UserMsg(text="choose option 1"))
await convo.turn(UserMsg(text="approved"))
convo.path.contains("repair_flow")
```

## Faults и stub'ы

Все faults/stub'ы — **одноразовые**, на следующий `run()`/`.turn()`:

```python
# not-run: illustrative
lab.fail("search", ConnectionError("unreachable"), times=1)
lab.fail("kubectl", RuntimeError("boom"), when=lambda args: args["resource"] == "pods")
lab.fail("slow_tool", TimeoutError(), delay=5.0)
lab.stub_tool("search", text="canned result")
lab.fail_resource("llm", ConnectionError("model down"))
lab.fail_resource("embedder", RuntimeError("no vectors"), method="embed")
lab.stub_resource("catalog", returns={"sku": "A1"})
lab.stub_resource("catalog", side_effect=[{"sku": "A1"}, KeyError("missing")])
```

`stub_resource(side_effect=[...])` следует mock-семантике: Exception поднимается,
остальное возвращается. `when(args)`/`when(args, kwargs)` сужают faults; `delay`
сначала спит. Исключения инструментов, пойманные tool-loop, превращаются в текст
observation, поэтому проверяйте и `result.tools.called("x")[0].error`.

## Record / replay

`mode=` управляет LLM за `resources.llm`:

- `"live"` — реальный провайдер;
- `"record"` — оборачивает и дописывает вызовы в `recording_path`;
- `"replay"` — без сети; расхождение поднимает `ReplayMiss`.

```python
# not-run: illustrative
lab = ScenarioLab(
    app,
    mode=mode_from_env(),
    recording_path="scenarios/data/calls.jsonl",
)
```

`mode_from_env()` читает `$REACTIFACT_SCENARIO_MODE` (его же ставит
`reactifact scenario --mode ...`).

## Golden snapshots

```python
# not-run: illustrative
result.assert_golden("scenarios/data/gpu.golden.json")
# later: REACTIFACT_GOLDEN_UPDATE=1 pytest
```

Отсутствующий файл или `update=True`/`REACTIFACT_GOLDEN_UPDATE=1` записывает
snapshot; drift падает.

## Trace-to-test регрессии

Превратите завершённый `RunTrace` в переиспользуемый JSON-сценарий через
`scenario_from_trace(trace)`. Он выводит seed-артефакты из внешних чтений
(чтений артефакта, который не писался во время запуска) и сохраняет outcome,
исполнявшиеся агенты, имена инструментов, типы записанных артефактов и
опциональные поля запроса. Если payload seed был обрезан лимитами trace (JSON
заканчивается на `…`), извлечение бросает `ScenarioError` — передайте `seed=`
явно (Pydantic-модель, `Artifact` или их последовательность). Для коммитимого
fixture'а из production trace фильтруйте seed'ы через
`include_seed_types=`/`exclude_seed_types=`, убирайте чувствительные ключи
через `redact_fields=("email", ...)` (рекурсивно заменяются на
`"[redacted]"`) и ограничивайте длинные строковые листья через
`max_string_chars=` (добавляет `…[truncated]`):

```python
# not-run: illustrative
from reactifact.testing import ScenarioLab, TraceScenario, scenario_from_trace

scenario = scenario_from_trace(result.trace, seed=Question(text="hello"))
scenario.save("scenarios/question.json")

# позже / в CI:
loaded = TraceScenario.load("scenarios/question.json")
verified = await loaded.verify(ScenarioLab(app))
assert verified.artifacts(Answer).exists().text == "..."

# или сразу привязать свежий lab:
bound = ScenarioLab.from_trace(app, result.trace, seed=Question(text="hello"))
verified = await bound.verify()
```

`verify()` перезапускает seed(ы) — сохраняя записанные id артефактов, чтобы
`context_hash`/golden snapshot оставались стабильными — и бросает
`AssertionFailure`, если разошлись outcome, выполненные инструменты, набор
агентов или `written_types`. Передайте `golden="tests/golden/run.json"` (и
`update_golden=True` или `REACTIFACT_GOLDEN_UPDATE=1`), чтобы заодно
проверить/обновить golden snapshot. Run detail в trace-дашборде даёт тот же
flow кнопкой **scenario** (чекбоксы seed-типов, redaction-поля, max string
chars) через `GET /api/traces/{id}/scenario`. Экспорт сценария есть и в CLI:

```bash
reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json \
  --seed-type Question --redact-field email --max-string-chars 2000 \
  --request-json '{"tenant": "acme"}'
# или прочитать trace из Postgres через --dsn postgresql://...
```

## Калибровочные фикстуры извлечения

Для качества извлечения `reactifact.testing` даёт калибровочный harness
отдельно от per-run receipt: `FixtureManifest`/`FixtureCase` замораживают
список фикстур (id + `input_sha256` + ожидаемая метка), `calibrate_extractor`
прогоняет extractor и возвращает `CalibrationReport` с хешем манифеста,
identity extractor'а, `n`, `seeds`, числами passed/failed и
false-negative/false-positive rates.

Предзарегистрированный манифест можно заякорить через `FixtureAnchor`
(`frozen_at`, `published_ref` — например, release/commit/receipt URL,
`witnessed_by`), а `scope` манифеста должен называть фальсифицируемую
популяцию и её исключения (расплывчатые значения вроде `"all"` отклоняются).
Фреймворк записывает anchor, но не может доказать, что он был опубликован до
получения выходов; `FixtureManifest.protocol_warnings()` и
`CalibrationReport.manifest_anchored`/`protocol_warnings` оставляют
незаякоренный манифест видимо незаякоренным. Авторство фикстур
(`FixtureManifest.authored_by`, отражается как
`CalibrationReport.fixture_authored_by`) отделено от
`CalibrationReport.extractor_author`.

```python
# not-run: illustrative
from datetime import UTC, datetime

from reactifact.testing import (
    build_fixture_manifest, calibrate_extractor, fixture_case,
)

manifest = build_fixture_manifest(
    [
        fixture_case("refund-1", b"refund ORD-1042", expected="positive"),
        fixture_case("norefund-1", b"what is the weather?", expected="negative"),
    ],
    authored_by="fixture-author",
    scope="refund-intent; excludes non-USD requests",
    frozen_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
    published_ref="https://github.com/bzdvdn/reactifact/releases/tag/v0.46.0",
    witnessed_by="ci:release",
)
report = await calibrate_extractor(
    manifest,
    {"refund-1": b"refund ORD-1042", "norefund-1": b"what is the weather?"},
    my_extractor,
    extractor_author="team:extraction",
    seeds=[0, 1],
)
```

Авторов фикстур стоит отделять от авторов extractor'а, а хеш манифеста
публиковать до просмотра выходов. Отчёт — измерение на данном распределении
фикстур, а не per-run сертификат: сам выбор фикстур остаётся claim'ом, который
хеширование делает аудируемым, но не репрезентативным.

## Отладка запуска

`result.explain()`/`scenario.explain()` дампит артефакты по типам, связи, путь,
tool/LLM-вызовы и ошибки. `result.report`/`ScenarioReport` агрегирует токены,
латентность, tool-вызовы и операции.

## Верификация внутри запуска

`reactifact.verify.Verify` применяет ground-truth-free метрики eval к живому
`Answer`, создаёт стабильный `VerificationResult`, а при сбое либо спрашивает
человека (`PendingQuestion(kind="approve")`), либо эмитит `VerificationFailed` для
перегенерирующей ноды. Пример типизированной Flow-проводки — `tests/test_verify.py`.

## Соответствие протоколов

Точки расширения — структурные контракты, а не базовые классы фреймворка.
`tests/test_protocol_conformance.py` покрывает минимальные реализации `Source`,
connectors, `LLMProvider`, `EmbeddingProvider`, `Tool`, `Tracer`, KV/append
backends, `Guardrail`, `Redactor`, `QuotaStore` и scheduler'ов.

## Запуск тестов

```python
# tests/conftest.py
pytest_plugins = ["reactifact.testing.pytest_plugin"]
```

Плагин запускает async-сценарии без `pytest-asyncio`, маппит `ScenarioSkip` в
skip и даёт fixture `scenario_lab`. Вне pytest:

```bash
reactifact scenario examples.repair.scenarios
reactifact scenario examples.knowledge.scenarios --mode replay
reactifact scenario --from-trace traces.db --run-id <id> --output scenario.json
reactifact check my_app.flow:build_flow --scenarios examples.repair.scenarios
```

Для оценки качества по датасету см. [Оценку](eval.md).
