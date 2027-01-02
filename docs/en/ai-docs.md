# Use docs with coding agents

Reactifact ships its API knowledge as an installable skill pack, so coding
agents (Claude Code, Codex, Cursor, OpenCode, aider, …) can use the current
`Flow` API instead of guessing from old `Pipeline`/`Step` examples.

```bash
# install the bundled skills into your project
reactifact skills install
reactifact skills install --target both   # .agents/skills/ + .claude/skills/
reactifact skills list
```

The pack lives in `reactifact/skills/` (core `reactifact` plus focused
`reactifact-agents`, `reactifact-llm`, `reactifact-rag`,
`reactifact-knowledge`, `reactifact-testing`, `reactifact-eval`,
`reactifact-observability`, `reactifact-from-langchain`,
`reactifact-from-crewai`). Each skill is a plain `SKILL.md` with runnable
snippets checked by CI.

For assistants that consume a documentation map instead of skills, use
[`llms.txt`](https://bzdvdn.github.io/reactifact/llms.txt) (also available in the
repository at [`docs/llms.txt`](https://github.com/bzdvdn/reactifact/blob/master/docs/llms.txt)).
It lists the canonical pages, examples and commands in a compact form.

## Recommended agent workflow

1. Install skills and read [`examples/flow_quickstart.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/flow_quickstart.py) or the [Quickstart](quickstart.md).
2. Ask the agent to validate changes with `reactifact validate` / `reactifact check` and the test suite.
3. For migration or unfamiliar control flow, point it at [Control flow](control-flow.md) and the [comparison](comparison.md).
4. Keep the package version pinned (`pip install reactifact==0.47.0`) so generated code matches the installed API.
