# Documentation

`reactifact` is a reactive, artifact-driven agent runtime. This directory holds
the MkDocs site (`mkdocs.yml`), English pages under `en/`, Russian mirrors under
`ru/`, and the static `llms.txt` map for coding agents.

## Languages

- **English** — [docs/en/](en/index.md)
- **Русский** — [docs/ru/](ru/index.md)

The site builds with `uv run --group docs mkdocs build --strict -d /tmp/mkdocs_out`.
See `mkdocs.yml` for navigation, `docs/en/control-flow.md` for Command/Send
equivalents, `docs/en/cookbook.md` for task-first recipes and
`docs/en/ai-docs.md` for working with coding agents.

## Key entry points

| Page | What it covers |
| --- | --- |
| [en/index](en/index.md) | product landing, quick start, capabilities |
| [quickstart](en/quickstart.md) | install, first Flow, LLM step, tools/HITL, RAG, chat |
| [concepts](en/concepts.md) | Context, Artifact, Patch, Flow, ports, provenance |
| [control-flow](en/control-flow.md) | Command/Send/reopen equivalents and loops |
| [cookbook](en/cookbook.md) | task-first recipes |
| [patterns](en/patterns.md) | nodes/ports, HITL, outbox, tool agents, budgets |
| [recipes](en/recipes.md) | builder functions and compositions |
| [testing](en/testing.md) | ScenarioLab, goldens, faults |
| [observability](en/observability.md) | traces, dashboard, SSE, replay |
| [examples](en/examples.md) | runnable reference apps |
| [comparison](en/comparison.md) | vs LangGraph, CrewAI, ActiveGraph |
| [api](en/api.md) | public API map; auto-generated [reference](reference/index.md) |
| [claims](en/claims.md) | claim-to-test map |

Russian pages mirror the English tree under `ru/`; the key Russian pages are
linked from the `Русский` section of the site navigation and from
[ru/index](ru/index.md).
