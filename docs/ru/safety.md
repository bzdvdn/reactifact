# Trust & safety

Четыре опциональных слоя библиотечного уровня для работы с недоверенным вводом
и несколькими арендаторами. Guardrails, авторизация и quota действуют на
**типизированные артефакты и доступ к ресурсам**, поэтому детерминированы и
тестируемы. Маскирование промпта — единственный слой на границе с моделью:
именно там данные покидают процесс. Всё по умолчанию выключено.

## Guardrails

Guardrail проверяет или переписывает данные артефакта *до коммита*. Каждый
`Create`/`Update`, который порождает агент, проходит проверку:

```python
from reactifact import RuntimeResources
from reactifact.guardrails import GuardrailPolicy, InjectionGuardrail, PIIGuardrail
from reactifact.redaction import RegexRedactor

resources = RuntimeResources(
    guardrails=GuardrailPolicy(
        [PIIGuardrail(redactor=RegexRedactor()), InjectionGuardrail()],
        on_violation="block",          # или "flag"
    ),
)
```

Guardrail — любой объект с `name` и `check(data, context) ->
GuardrailDecision`. Решение — `allow`, `redact` (с заменой `data`), `violation`
(отдать решение политике через `on_violation`) или `block`/`flag` (переопределить
политику для этого guardrail). Встроенные:

| Guardrail | Что проверяет |
| --- | --- |
| `PIIGuardrail(redactor=…)` | редактирует PII в строковых полях через любой `Redactor` |
| `InjectionGuardrail()` | консервативный лексикон prompt-injection |
| `DenyListGuardrail(patterns, …)` | заданный пользователем deny-list |
| `SizeGuardrail(max_chars, field=…)` | ограничение длины ввода |
| `PatternGuardrail(patterns, …)` | общая regex-форма |

`block` бросает `GuardrailViolation` из `arun()` (или роняет генерацию при
`isolate_errors=True`); `flag` пишет метрику
`reactifact_guardrail_triggered_total` и пропускает артефакт. Редактирование
идёт по порядку, поэтому `PIIGuardrail` может очистить текст до того, как его
увидит `InjectionGuardrail`. Guardrails применяются к артефактам агентов; чтобы
проверить засеянный ввод, вызовите `policy.evaluate(data, context)` сами.

## Маскирование промпта

Guardrails решают, что может попасть в `Context`; маскирование решает, что
может покинуть процесс **в сторону модели**. Это обёртка провайдера (та же
форма, что `CachingLLM`/`BudgetLLM`), поэтому она покрывает `complete`,
`stream` и `structured` для любого провайдера:

```python
from reactifact.masking import (
    DictionaryDetector,
    MaskingLLM,
    MaskingPolicy,
    RegexDetector,
)

resources = RuntimeResources(
    llm=MaskingLLM(
        provider,
        detectors=[
            DictionaryDetector({"ООО Ромашка": "org-a"}),
            RegexDetector(),                     # email, SSN, IBAN, ключи
        ],
        policy=MaskingPolicy(actions={"api_key": "block"}),
    ),
)
```

Каждое совпадение заменяется типизированным плейсхолдером
(`[[EMAIL:ab12cd34]]`) до отправки, а в ответе восстанавливается до того, как
его увидит шаг, поэтому артефакты и сессия хранят оригиналы. Токены
детерминированы по `scope`: история, замаскированная заново на следующем ходу,
сохраняет те же плейсхолдеры, а обратный словарь на вызов содержит только
совпавшие значения — память растёт вместе с промптом, а не со словарём
(10k или 1M терминов).

`scope` фиксируется при создании обёртки. Процесс, обслуживающий несколько
тенантов, должен строить `MaskingLLM` на тенанта (или на ход через фабрику
resources): общий инстанс даёт одинаковый токен для одного и того же значения
у разных тенантов, и вендор может их сопоставить. Обратный словарь всё равно
на вызов, поэтому unmask между тенантами не пересекается.

`DictionaryDetector` ищет по нормализованным n-граммам слов (а не по наивному
trie) и требует явного выбора хранилища: `storage="memory"` (по умолчанию) или
`storage="sqlite"` для очень большого или общего набора терминов.
`MaskingPolicy` задаётся по kind: `allow` — отправить как есть, `mask` —
подставить плейсхолдер (по умолчанию), `block` — бросить `MaskBlocked` до
сетевого вызова. `system`-сообщения по умолчанию не маскируются, чтобы примеры
плейсхолдеров в промпте не ломались.

Маскирование ставится **снаружи** кэша, чтобы ключ кэша содержал плейсхолдеры:

```python
llm = MaskingLLM(CachingLLM(BudgetLLM(provider)))
```

Обёртка добавляет одно короткое system-сообщение, когда в запросе реально
появились плейсхолдеры («копируй их дословно»), поэтому промпт приложения
остаётся про задачу. Передайте `placeholder_hint=False`, если приложение само
управляет этим, или строку, чтобы заменить текст. `verify` пересканирует
замаскированный текст и включён по умолчанию; на очень большом словаре и
длинной истории это удваивает детекцию, поэтому отключайте только по замеру.

Слой не даёт дословным значениям уйти вендору, но не мешает модели вывести их
и не покрывает `request.extra` или аргументы инструментов. Используйте его
вместе с `PIIGuardrail` (граница артефакта) и `Redactor` (трейсы).

Запускаемый офлайн пример: `python -m examples.masking` (`examples/masking/`).
Добавьте `--live`, чтобы отправить маскированный справочник реальному
провайдеру из `OPENROUTER_API_KEY`/`OPENAI_BASE_URL` и глазами проверить, что
уходит по проводу.

## Authorization

`Principal` (пользователь/арендатор/сервис, от имени которого идёт прогон) плюс
политика, гейтящая, что ему можно:

```python
from reactifact.authz import PermissionPolicy, Principal

resources = RuntimeResources(
    principal=Principal(id="alice", capabilities=("analyst",)),
    authorizer=PermissionPolicy(
        {"analyst": {"run:*", "create:Answer"}},
        default_allow=False,           # анонимные principals запрещены
    ),
)
```

`PermissionPolicy.grants` сопоставляет capability шаблонам `"action:resource"`
(`"run:*"`, `"create:*"`, `"*"`). Рантайм энфорсит `run` (имя агента) и
`create`/`update`/`delete` (тип артефакта); цикл инструментов энфорсит
`execute` (имя инструмента); шаг проверяет через инжектированный `access: Access` —
`access.can("read", id)` для ветвления или `access.require("read", id)`, чтобы
бросить исключение. Отказ бросает `AuthorizationError`.

### Политика инструментов и одобрения

`ToolLoop(tool_policy=...)` добавляет декларативную проверку перед
`guard_tool`; она локальна для цикла и при наличии использует authorizer из
`Context`:

```python
from reactifact.tools import DefaultToolPolicy, ToolLoop

loop = ToolLoop(
    system="...",
    tools=[read_file, delete_file],
    tool_policy=DefaultToolPolicy(),
)

# явные переключатели, когда цикл сам владеет обработкой одобрений:
policy = DefaultToolPolicy(
    allow_destructive=True,             # разрешить destructive-инструменты
    require_approval_for_mutating=True, # спрашивать и для mutating
    respect_authz=True,                 # по умолчанию: отказ, если authorizer против
)
```

Каждая проверка возвращает `ToolPolicyDecision(action="allow"|"deny"|"approve",
reason=, code=, policy=)`. `DefaultToolPolicy` читает metadata `Tool.destructive`,
`Tool.requires_approval` и `Tool.mutating`; отказ даёт `FORBIDDEN`, инструмент,
требующий одобрения — `APPROVAL_REQUIRED`. В blocking-цикле оба превращаются в
неуспешное наблюдение `TOOL_BLOCKED`, причина которого начинается с кода, а
каждое решение пишется как trace-decision `tool_policy` (для аудита/`--why`).
Свои политики реализуют `evaluate(tool, call, context)` sync или async;
`policy_guard(policy)` адаптирует её под обычный async-хук формы
`guard_tool`.

В HITL-циклах передайте ту же политику в `ToolUseHITL(tool_policy=...)` или
`create_tool_agent(..., hitl=True, tool_policy=...)` (при `hitl=False`
`tool_policy` отклоняется). Политика владеет approval-гейтом: `"allow"`
выполняет вызов, включая destructive-инструменты, которые политика явно
разрешила; `"deny"` превращается в наблюдение `Observation` для модели
(`FORBIDDEN: ...` или свой код) без выполнения инструмента; `"approve"`
создаёт `PendingQuestion(kind="approve")` с кодом/причиной политики в `notes`
(`policy`, `policy_action`, `policy_code`, `policy_reason`) и в тексте вопроса.
Ответ человека `yes`/`{"approved": true}` возобновляет и выполняет вызов, отказ
возвращает модели «not approved». Каждая проверка пишется как trace-decision
`tool_policy` с деталями `tool`, `call_id`, `action`, `code`, `policy`,
`query_id` и `step`.

## Quota

`Budget` ограничивает один ход; quota ограничивает principal между ходами:

```python
from reactifact.quota import Quota, QuotaTracker

resources = RuntimeResources(
    principal=Principal(id="acme"),
    quota=QuotaTracker(Quota(max_tokens=1_000_000, window_seconds=86_400)),
)
```

Рантайм проверяет квоту в начале каждого хода; исчерпанный ключ выставляет
`RunOutcome.QUOTA_EXCEEDED` и ничего не запускает. Расход считается за ход через
`QuotaLLM` (попадания в кэш не списываются). Хранилище по умолчанию —
в процессе (как `InMemoryRateLimiter` в LangChain): между воркерами не
координируется; передайте `store=` (крошечный протокол `QuotaStore`) поверх
общего состояния для кластера.

## Связь с остальными примитивами

`Redactor` (редактирование трейсов) и гейт одобрения destructive-инструментов
существовали раньше и работают сами по себе; trust & safety сводит их в
политику и добавляет авторизацию и квоту. `MetricsTracer` пишет срабатывания
guardrails и исходы quota-exceeded, поэтому «почему ход заблокирован» видно из
тех же трейсов и метрик.


## Опциональная песочница для недоверенного кода

Слои guardrails, masking, authorization и quota выше управляют *артефактами и
ресурсами*, но не изолируют произвольное исполнение кода. Локальные `Tool` и
Flow-узлы работают в процессе и должны быть доверенными. Для кода,
сгенерированного моделью, или недоверенных команд используйте опциональную
границу [песочницы](sandbox.md) (`reactifact.sandbox`): backend-agnostic
`SandboxBackend`, fail-closed политику, `SandboxTool` и запись в trace. Fallback
в локальное исполнение отсутствует.
