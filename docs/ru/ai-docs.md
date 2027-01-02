# Документация для coding-агентов

Reactifact поставляет знание API как устанавливаемый набор skills, чтобы
coding-агенты (Claude Code, Codex, Cursor, OpenCode, aider и др.) использовали
актуальный `Flow` API, а не устаревшие примеры с `Pipeline`/`Step`.

```bash
# установить встроенные skills в проект
reactifact skills install
reactifact skills install --target both   # .agents/skills/ + .claude/skills/
reactifact skills list
```

Пакет лежит в `reactifact/skills/` (базовый `reactifact` и профильные
`reactifact-agents`, `reactifact-llm`, `reactifact-rag`,
`reactifact-knowledge`, `reactifact-testing`, `reactifact-eval`,
`reactifact-observability`, `reactifact-from-langchain`,
`reactifact-from-crewai`). Каждый skill — обычный `SKILL.md` с runnable
сниппетами, которые проверяются CI.

Ассистентам, которым нужна карта документации, а не skills, подойдёт
[`llms.txt`](https://bzdvdn.github.io/reactifact/llms.txt) (в репозитории —
[`docs/llms.txt`](https://github.com/bzdvdn/reactifact/blob/master/docs/llms.txt)):
там компактно перечислены канонические страницы, примеры и команды.

## Рекомендуемый workflow для агента

1. Установите skills и откройте [`examples/flow_quickstart.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/flow_quickstart.py) или [Quickstart](quickstart.md).
2. Просите агента проверять изменения через `reactifact validate` / `reactifact check` и тесты.
3. Для миграции и незнакомого control flow дайте ему [Управление потоком](control-flow.md) и [Сравнение](comparison.md).
4. Фиксируйте версию (`pip install reactifact==0.47.0`), чтобы сгенерированный код совпадал с установленным API.
