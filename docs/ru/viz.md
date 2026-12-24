# Визуализация и CLI

`reactifact.viz` рендерит систему в **Mermaid**. Рисовать граф исполнения нечего —
runtime выводит исполнение из изменений состояния, — поэтому две честные
диаграммы: *статическая карта* и *живое состояние*:

| Функция | Что рисует |
| --- | --- |
| `blueprint(agents, branches=...)` | статическая карта: типы артефактов = ноды, агенты = рёбра (`Consume` / `creates` / `lifecycle`); branch cases — подписанные subgraph'ы |
| `context_to_mermaid(context)` | живой граф провенанса: артефакты сгруппированы по типам, связи `patch.link` |
| `trace_to_mermaid(trace)` | один запуск как `sequenceDiagram`: спаны по времени, записи/чтения, LLM-вызовы |
| `trace_provenance_to_mermaid(trace)` | **граф доказательств** запуска: записанные артефакты как ноды, рёбра `patch.link` (§34, §54) |

Все три — чистые функции, возвращающие строку, без зависимостей: вставляйте вывод
в GitHub, Notion или [mermaid.live](https://mermaid.live).

## Таблица проводки

`flow.wiring()` — читаемое представление тех же объявлений: одна строка на
ноду (`wake`, `gate`, `reads`, `produces`, `deletes`, `scope`) плюс инвентарь
артефактов с ролями `seed`/`internal`/`terminal` и группами, которые их
производят/читают. `flow.artifacts()` возвращает только инвентарь.

Чтения помечаются как типы: `T` — обязательный, `T?` — optional, `T[]` —
список. Branch-кейс виден inline (`wake=ResearchTurn[case=answerable]`,
`gate=branch:answerable`); у не-branch гейта есть источник
(`gate=RewrittenQuery (select)`, `gate=Evidence (reaction)`); шаг на typed
readiness показывает `gate=implicit`.
`wiring(validate=True)` (по умолчанию) помечает
строки и артефакты `!!` (error) и `~` (warning) из `validate()`;
`wiring(validate=False)` — быстрый режим «как объявлено».

```python
report = flow.wiring()
print(report.to_text())        # fixed-width таблица для терминала
print(report.to_markdown())    # Markdown-таблица для PR/docs
print(report.why("answer_builder"))       # branch, gates, reads, deletes
print(report.artifact("ResearchTurn"))    # producers/consumers/required_by
print(report.to_mermaid())                # artifact-first поток
```

`flow.wiring(validate=False).to_mermaid()` — artifact-first поток без таблицы.
Он включает все read-рёбра, поэтому seed-артефакты (вопрос, политика)
остаются связанными, даже если ноду будит другой артефакт.

CLI-спека модуля может быть готовым объектом или zero-arg фабрикой:
`module:build_flow` работает для `contracts`, `validate`, `graph` и
`trace --wiring`. `contracts` принимает `Flow`/`Application`/compiled Flow
напрямую и сохраняет seed/answer schemas и валидированный wiring.

Сужать и сравнивать снимки можно из Python:

```python
report.filter(group="answer_builder")   # одна группа/нода
report.filter(artifact="ResearchTurn")  # один тип и его шаги
report.diff(previous)                   # +added/-removed/~changed шаги и артефакты
report.overlay(trace)                   # ✓ran/✗not run, фактические produces и missing
```

`overlay()` текстовый и работает с любым trace, у которого есть `spans`: он
помечает, какие объявленные ноды сработали, их trigger и фактические writes,
а также объявленные выходы, которых не появилось. `WiringReport.schema()` — опубликованная Draft 2020-12 JSON Schema, `to_json()` сериализует тот же payload, `reactifact contracts --schema` печатает её без загрузки Flow. `to_dict()` содержит
`schema_version` для стабильных снимков.

Страница contracts (`create_contracts_router` / `create_http_app`) показывает
то же представление: Wiring-таблицу, artifact-first flow, group graph и
свёрнутое дерево контрактов. `/api/contracts` включает `wiring`;
`/contracts.md` — секцию `## Wiring`.

Та же таблица доступна из CLI:

```bash
reactifact contracts app.flow:build_flow --format table --group answer_builder
reactifact contracts app.flow:build_flow --format table --artifact ResearchTurn
```

`StepWiring.signature` — компактная однострочная форма для одной строки wiring:
`classify: Question -> Intent`.

## CLI

```bash
python -m reactifact run app.flow:build_flow "почему checkout недоступен?"
reactifact graph examples.knowledge.agents        # все агенты модуля
python -m reactifact graph examples.knowledge.agents:Planner # один агент
python -m reactifact graph examples.knowledge.agents --check --seed UserQuery --terminal Answer
python -m reactifact context examples/knowledge/sessions/sessions.sqlite3
python -m reactifact trace traces.db [run_id]
python -m reactifact trace traces.db [run_id] --wiring app.flow:build_flow
python -m reactifact trace --dsn postgresql://... [run_id] --wiring app.flow:build_flow
python -m reactifact trace --dsn postgresql://... --scope tenant-a
python -m reactifact contracts examples.knowledge.agents  # контракты в Markdown
python -m reactifact contracts examples.knowledge.agents --format json
reactifact check app.flow:build_flow --scenarios app.scenarios
reactifact daemon app.flow:build_flow --seed app.seeds:next_tick --interval 60
reactifact new agent my-agent
reactifact dev app.main:app
reactifact demo --web
```

- `validate`, `graph --check` и `check` читают `[tool.reactifact]` из
  `pyproject.toml` (`agents`, `seeds`, `terminal`, `budget`, `scenarios`,
  `evals`, `overall`, `gates`), если соответствующие флаги не заданы; флаги
  приоритетнее.
- `check` — единый quality-gate: статические контракты, любое число
  `@scenario`-модулей и опциональный eval `Dataset` против `Flow`/`Application`
  (`--gate KEY=VALUE`, `--overall`); при провале стадии выходит с ненулевым
  кодом.
- `daemon` крутит `Flow`/`Application` по интервалу (`--seed module:fn` сеет
  каждый тик); `new agent` создаёт минимальный one-file Flow; `dev` поднимает ASGI-апп
  с reload и печатает URL приложения/`/contracts`/`/traces`; `demo --web`
  показывает demo без ключей в браузере.
- `graph` находит module-level `Flow`/`Application` (или явный `module:Attr`),
  затем печатает blueprint. С `--check` вместо отрисовки
  запускает `validate_contracts`: неизвестные входы — errors (exit 1), dead
  outputs/unreachable/cycles — warnings; `--seed TYPE`/`--terminal TYPE` можно
  повторять.
- `contracts` печатает объявленную поверхность (ноды, consumes/produces, tools,
  timeout/retry) в Markdown или JSON; без запуска и LLM.
- `context` читает сохранённую сессию из KV-бэкенда (директория файлов или
  SQLite) и печатает её граф провенанса; `--session` выбирает сессию,
  `--limit` ограничивает число артефактов.
- `trace` читает запуск из базы `TraceStore` (по умолчанию — последний запуск).

## В дашборде

Приложение может смонтировать те же контракты как страницу через
`reactifact.contracts.web.create_contracts_router(agents)` — `/contracts` (HTML), `/api/contracts`
(JSON) и `/contracts.md` (Markdown). Это opt-in, с поддержкой Basic auth.

Страница запуска (`/traces/<run_id>`) рендерит диаграмму трассы вживую через
Mermaid, с кнопкой `copy` и исходником в раскрывающемся `<pre>`; если браузер
офлайн (нет Mermaid JS) — показывается текст исходника.