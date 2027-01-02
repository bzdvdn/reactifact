# Reactifact

**Аудируемые агенты для Python.** Объявляйте типизированные Pydantic-артефакты
и обычные Python-ноды; Reactifact выводит путь из состояния, коммитит один
атомарный патч на ноду, связывает каждый ответ с его входами и записывает
`context_sha256`, который можно детерминированно воспроизвести. Офлайн, три
core-зависимости, без API-ключа.

[English](../en/index.md) · [Русский](index.md)

<p align="center">
  <img src="../img/reactifact-flow-hero-047.gif" alt="Reactifact 0.47: state, chain, fanout, node и receipt" width="900">
</p>

> **Это:** Python-библиотека (3 core-зависимости) · один процесс ·
> типизированные версионируемые артефакты с провенансом · детерминированный
> replay · сценарии, evals и трейсы в комплекте · опциональная code-first база знаний
>
> **Это не:** managed-платформа · распределённая очередь задач · готовый
> маркетплейс агентов/инструментов

## Попробовать за 30 секунд

```bash
pip install reactifact
reactifact demo                 # вычисленный ответ + провенанс + тот же хеш при повторе
reactifact new agent my-agent   # или: reactifact new app my-app
```

`reactifact demo` работает офлайн, без вызовов модели. Из checkout'а
репозитория можно запустить proof надёжности:

```bash
uv run python -m examples.reliability_proof
```

```text
1. provenance + deterministic replay
   answer: approve ORD-1042 · why: Answer -> supported_by -> approve
   context sha256: 9df6690f... · second run: same hash
2. crash after an effect -> redelivery
   action=dispatched intent=succeeded external_calls=0 ledger_attempts=1
3. trace -> redacted regression scenario
   redacted token: [redacted] · verified run: HELLO
```

Подробности: [Replay](replay.md), [Durability и восстановление](durability.md),
[Observability](observability.md) и [карта claim → тест](claims.md).

## Почему Reactifact

- **Типизированный граф `Flow`, а не изменяемый state dict.** Ноды — типизированные
  Python-функции; рёбра — типизированные артефактные порты с lifecycle-событиями.
  Диспетчеризация выводится из существующих артефактов — без `Command(goto=...)`
  и скрытых ключей состояния.
- **Доказательства, а не логи.** Каждый производный артефакт связан со своими
  входами, каждый ответ несёт context hash, а повторный запуск проверяется по хешу.
- **Весь цикл встроен.** Контракты и expectations, версионированные branch/merge,
  HITL как возобновляемое состояние, `ScenarioLab`, dataset evals, трейсы, replay
  и contracts-страница живут в одном рантайме.
- **Одно определение — много поверхностей.** Один и тот же `Flow` работает как
  библиотека, CLI, HTTP-сервис, чат, daemon или MCP-сервер.

Если вы знаете FastAPI, форма знакомая — типизированные модели, DI, app и test
client — но обработчики реагируют на изменения состояния, а не на URL. Если
знаете LangGraph, в [Управлении потоком](control-flow.md) есть таблица
соответствий `Command` / `Send` / interrupts / checkpoints.

## Выберите путь

| Что нужно | Начните с | Дальше |
| --- | --- | --- |
| Увидеть в деле (без API-ключа) | `reactifact demo` | [Quickstart](quickstart.md), [Cookbook](cookbook.md) |
| Проверить заявления о надёжности | `uv run python -m examples.reliability_proof` | [Replay](replay.md), [Durability](durability.md), [Claims](claims.md) |
| Освоить актуальный API | [Концепции](concepts.md), [Управление потоком](control-flow.md) | [Cookbook](cookbook.md), [Паттерны](patterns.md) |
| Собрать knowledge-ассистента | [База знаний](knowledge.md) + `examples/knowledge_formats` | [Sources](sources.md), [Примеры](examples.md) |
| Добавить tools / approvals / HITL | [Quickstart §1](quickstart.md) | [Паттерны](patterns.md), [Рецепты](recipes.md) |
| Тестировать и оценивать агента | [Тестирование](testing.md), [Eval](eval.md) | [Replay](replay.md), [Claims](claims.md) |
| Отлаживать production-запуск | [Observability](observability.md) | [Трейсы](observability.md), [Replay](replay.md), [CLI](viz.md) |
| Форкнуть checkpoint и сравнить | `uv run python -m examples.fork_and_diff` | [Ветвление](branching.md), [Replay](replay.md) |
| Использовать docs с coding-агентом | [Docs для coding-агентов](ai-docs.md) | `reactifact skills install`, [`llms.txt`](../llms.txt) |
| Сравниться с другими фреймворками | [Почему reactifact](why-reactifact.md) | [Сравнение](comparison.md), [Управление потоком](control-flow.md) |

## Что внутри

| Задача | Что даёт Reactifact |
| --- | --- |
| типизированная оркестрация | `Flow`, `flow.node`, `flow.chain`, `flow.fanout`, `flow.join`, stages |
| human approval / HITL | `PendingQuestion`, `Human[T]`, `Chat.respond`, typed answers через `/api/chat/answer` |
| tool policies и безопасность | `ToolPolicy`, `ToolUseHITL`, `ToolPacing`, guardrails, expectations, waivers, quarantine |
| durable runs и side effects | sessions, checkpoints, outbox, `EffectLedger` / `PostgresEffectLedger`, `LedgerOutboxDispatcher` |
| аудит и провенанс | `context_sha256`, `build_report`, `context.why/sources/related`, capture attestations |
| детерминированный replay | replay verification, `verify_replay_state`, `TraceScenario`, golden scenarios |
| evals и тестирование | `ScenarioLab`, dataset evals, метрики, LLM judge, `reactifact check` |
| observability | trace store (SQLite/PostgreSQL), `/traces` dashboard, SSE live updates, contracts page, snapshot/diff, compare runs |
| интеграции | MCP client/server, A2A, FastAPI, PostgreSQL, SQLite, knowledge/RAG |
| деплой | CLI, `reactifact new app/daemon`, chat, HTTP, daemon, MCP и A2A-адаптеры |

## Сверх этого: проверяемый ответ

[`examples/fintech_audit`](https://github.com/bzdvdn/reactifact/tree/master/examples/fintech_audit) — CSV транзакций, CSV
бюджета и документ политики, без API-ключа. Число никогда не считает модель;
это делает обычный Python, а ответ связан со своими доказательствами:

```bash
uv run python -m examples.fintech_audit.main --brief
```

```text
variance vs budget: +12.5%   ($45,000 факт vs $40,000 бюджет, порог 10% -> превышен)
answer sha256 5461290d…  ·  context sha256 24449f6f…
повторный прогон даёт тот же хеш — или проверьте сохранённый запуск:
  reactifact replay <store> --session <id> --verify 24449f6f…
```

## Как это работает

```text
                                   EVENT (created/updated)
                                          │
                                          ▼
CONTEXT ───────► ARTIFACTS ──► NODES REACT ──effects──► EFFECTS
   ▲                 │                                            │
   │                 │                                            │  compile
   └────── CONTEXT' ◄────────────────┘ PATCH ◄────────────────────┘
```

Вы описываете *какие данные существуют*, *какие артефакты есть* и *что ноды
могут с ними делать*. Runtime выводит диспетчеризацию, коммитит один патч и
записывает receipt. Ментальная модель — в [Концепциях](concepts.md), полный
дизайн-аргумент — в [Почему reactifact](why-reactifact.md).

## Карта документации

- **Старт:** [Quickstart](quickstart.md), [Концепции](concepts.md), [Управление потоком](control-flow.md), [Cookbook](cookbook.md)
- **Сборка:** [Effects](effects.md), [Sources](sources.md), [База знаний](knowledge.md), [Провайдеры](providers.md), [Рецепты](recipes.md), [Паттерны](patterns.md), [Eval](eval.md), [Безопасность](safety.md), [Тестирование](testing.md), [MCP](mcp.md), [A2A](a2a.md)
- **Эксплуатация:** [Модель исполнения](scheduler-semantics.md), [Observability](observability.md), [Durability](durability.md), [Ветвление](branching.md), [Replay](replay.md), [Sandbox](sandbox.md), [CLI](viz.md), [Troubleshooting](troubleshooting.md)
- **Справочники:** [API](api.md), [auto-generated reference](../reference/index.md), [Примеры](examples.md), [Claims](claims.md), [Стабильность API](api-stability.md)
- **Сравнение и миграция:** [Почему reactifact](why-reactifact.md), [Сравнение](comparison.md), [Миграция](migrating.md), [Port matrix](port-matrix.md)
- **Для coding-агентов:** [Docs для coding-агентов](ai-docs.md), [`llms.txt`](../llms.txt)
