# Replay (§55)

Replay отвечает на конституционный вопрос — **«почему агент произвёл этот
ответ?»** — конкретно. Коммиты детерминированы (§14), поэтому состояние контекста
восстанавливается *без запуска агентов*, а каждый LLM-вызов можно записать —
и запуск *воспроизводится точно*.

## Запись и воспроизведение на уровне провайдера

`ReplayLLM` — студия записи вызовов модели. Два прохода:

```python
from reactifact.replay import ReplayLLM

# проход 1 — записать настоящий запуск
resources = RuntimeResources(
    llm=ReplayLLM("calls.jsonl", mode="record", inner=real_llm)
)
runtime.run()                          # дописывает каждый вызов в calls.jsonl

# проход 2 — воспроизвести без сети
resources = RuntimeResources(llm=ReplayLLM("calls.jsonl", mode="replay"))
runtime.run()                          # те же артефакты, те же ответы
```

- **`mode="record"`** оборачивает реальный провайдер и дописывает каждую пару
  `(request → response)` (model, temperature, response_format, messages →
  text, usage) одной JSONL-строкой.
- **`mode="replay"`** отвечает *точно* на записанные вызовы. Вызов, не
  совпадающий с записью, бросает `ReplayMiss` — нельзя отвечать неверным
  результатом (§59). На уровне `structured_llm` miss честно деградирует в `None`
  (обычный путь фолбэка).

Так как детерминированные пути (гарды, вычисления, маршрутизация) не меняются,
повторённый запуск даёт идентичные артефакты — и по воспроизведённому состоянию
можно пройтись (или отрисовать `context_to_mermaid`), чтобы объяснить ответ.

## Запись и воспроизведение tool-вызовов

Та же идея для framework tool-вызовов (`execute_tool`, который используют
`ToolUse`/`run_tool_loop`):

```python
from reactifact.replay import RecordingToolRecorder, ReplayToolRecorder

record = RuntimeResources(tool_recorder=RecordingToolRecorder("tools.jsonl"))
# ... один запуск; каждый execute_tool пишет name/args/output (или exception)

replay = RuntimeResources(tool_recorder=ReplayToolRecorder("tools.jsonl"))
# ... повторный запуск; совпадение по (tool, точные args), FIFO для повторов
```

Вызов без записи бросает `ReplayMiss` — никогда неверный tool-результат.
Записанное исключение перебрасывается как `RuntimeError` с исходным сообщением.
И `execute_tool(...)`, и прямой `tool.execute(...)` внутри хода Runtime
инструментируются (wrapper стоит на самом `Tool`); для прямых вызовов вне
Runtime откройте тот же scope через `begin_tool_runs`/`end_tool_runs`.

## Один вызов: `Runtime.replay_run`

`Runtime.replay_run()` временно ставит replay-обёртки, прогоняет обычный ход и
восстанавливает resources:

```python
await runtime.replay_run(
    llm_recording="calls.jsonl",
    tool_recording="tools.jsonl",
    model="claude-sonnet-4-6",   # часть ключа LLM-записи
)
```

`save=False` (по умолчанию) отцепляет сессию, чтобы replay не перезаписал
записанную; `save=True` — если нужно осознанно сохранить воспроизведённые
артефакты.

## Проверить, что запуск воспроизводится

Запись фиксирует модель, но запуск воспроизводим только если детерминировано и
всё остальное — обычно ломают авто-id артефактов (`uuid4`), wall-clock время и
случайность. `verify_run` прогоняет пайплайн несколько раз под записанной
моделью **и строгими детерминированными id**, затем сравнивает `context_hash`:

```python
from reactifact import Context, Application
from reactifact.replay import verify_run


async def build(resources):
    # PIPELINE is the definition used above (or `pipeline.to_application()`).
    context = Context(resources=resources)
    context.create(Question(...))
    await PIPELINE.to_application().runtime(context).arun()
    return context


report = await verify_run(build, recording="calls.jsonl")   # прогонит дважды
assert report.ok, report.hashes
```

Расхождение — это реальная недетерминированность в вашем коде (нестабильный id,
`time.time()`, `uuid4()` в данных артефакта, порядок), а не разброс модели:
`report.hashes` показывает разошедшиеся отпечатки. Когда ресурсы строите сами,
передача `RuntimeResources(id_factory=counter_ids())` даёт артефактам без
явного id стабильные вида `Model:0000` вместо `uuid4` — часто это и есть всё
исправление. Так делает пример [`fintech_audit`](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit),
поэтому повторный прогон печатает тот же `context sha256`.

## Детерминированный реплей состояния

Чекпоинт сессии несёт полную цепочку коммитов. Восстанавливайте состояние на
конкретном коммите без исполнения агентов:

```python
from reactifact.replay import replay_context, replay_summary
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.session import SessionStore

store = SessionStore(SQLiteKVBackend("sessions.sqlite3"))
context = await replay_context(store, session_id, version=7)   # состояние на коммите 7
print(replay_summary(context))                                  # счётчики, по типам
```

## CLI

```bash
python -m reactifact replay sessions.sqlite3 --session demo --diagram
```

Печатает сводку воспроизведённого состояния (`version · artifacts · relations ·
pending questions`, разбивка по типам артефактов; строка `dispatched / pending /
failed`, если запуск использовал outbox, §42) и, с `--diagram`, граф провенанса в
Mermaid. `--version` отматывает на конкретный коммит.

Replay — это **реконструкция состояния, а не повторное исполнение**: он никогда
не запускает runtime, поэтому записанный `PendingAction` (письмо, webhook)
читается как состояние и никогда не пере-отправляется. В этом и смысл — можно
объяснить, *почему* агент так поступил, не поступая так снова.