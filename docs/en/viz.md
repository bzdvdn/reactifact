# Visualization & CLI

`reactifact.viz` renders the system as **Mermaid** strings. There is no execution
graph to draw — the runtime derives execution from state changes — so the two
honest diagrams are the *static map* and the *dynamic state*:

| Function | What it draws |
| --- | --- |
| `blueprint(agents, branches=...)` | static map: artifact types = nodes, agents = edges (`Consume` / `creates` / `lifecycle`); branch cases become labelled subgraphs |
| `context_to_mermaid(context)` | live provenance graph: artifacts grouped by type, `patch.link` relations |
| `trace_to_mermaid(trace)` | one run as a `sequenceDiagram`: spans over time, writes/reads, LLM calls |
| `trace_provenance_to_mermaid(trace)` | one run's **evidence graph**: written artifacts as nodes, `patch.link` edges (§34, §54) |

All three are pure string functions — no dependencies, paste the output into
GitHub, Notion, or [mermaid.live](https://mermaid.live).

## Wiring table

`pipeline.wiring()` is the reading view of the same declarations: one row per
step (`wake`, `gate`, `reads`, `produces`, `deletes`, `scope`) plus an artifact
inventory with `seed`/`internal`/`terminal` roles and the groups that
produce/consume each type. `pipeline.artifacts()` returns just the inventory.

Reads use type-like markers: `T` required, `T?` optional, `T[]` a list. A
branch case is inline (`wake=ResearchTurn[case=answerable]`,
`gate=branch:answerable`); a non-branch gate is suffixed with its source
(`gate=RewrittenQuery (select)`, `gate=Evidence (reaction)`); a step that
relies on typed readiness shows `gate=implicit`.
`wiring(validate=True)` (the default) prefixes rows
and artifacts with `!!` errors and `~` warnings from `validate()`;
`wiring(validate=False)` is the fast "as declared" view.

```python
report = pipeline.wiring()
print(report.to_text())        # fixed-width table for a terminal
print(report.to_markdown())    # Markdown table for a PR/docs page
print(report.why("answer_builder"))       # branch, gates, reads, deletes
print(report.artifact("ResearchTurn"))    # producers/consumers/required_by
print(report.to_mermaid())                # artifact-first flow
```

`pipeline.artifact_mermaid()` is the artifact-first flow without the table.
It includes every read edge, so seed artifacts such as a question or a
policy stay connected even when another artifact wakes the step.

CLI module specs may be a ready object or a zero-argument factory:
`module:build_pipeline` works for `contracts`, `validate`, `graph` and
`trace --wiring`. `contracts` accepts a `Pipeline`/`Application` directly and
keeps its seed/answer schemas and validated wiring.

Narrow and compare snapshots without leaving Python:

```python
report.filter(group="answer_builder")   # one group/step
report.filter(artifact="ResearchTurn")  # one type and its steps
report.diff(previous)                   # +added/-removed/~changed steps and artifacts
report.overlay(trace)                   # ✓ran/✗not run, actual produces and missing types
```

`overlay()` is text-first and works with any trace exposing `spans`; it marks
which declared steps ran, their trigger type and actual writes, plus declared
outputs that never appeared. `to_dict()` carries `schema_version` for stable
snapshots; `WiringReport.schema()` returns the published Draft 2020-12 JSON
Schema and `to_json()` serializes the same payload. `reactifact contracts
--schema` prints it without loading a pipeline.

The contracts page (`create_contracts_router` / `create_http_app`) shows the
same view: a Wiring table, an artifact-first flow, the group graph and the
collapsed contract tree. `/api/contracts` includes `wiring`; `/contracts.md`
includes the `## Wiring` section.

The same table is available from the CLI:

```bash
reactifact contracts app.pipeline:pipeline --format table --group answer_builder
reactifact contracts app.pipeline:pipeline --format table --artifact ResearchTurn
```

`Step.signature()` is the compact one-line form for a single step:
`classify: Question -> Intent`.

## CLI

```bash
python -m reactifact run app:pipeline "why is checkout down?"
reactifact graph examples.knowledge.agents        # all agents of a module
python -m reactifact graph examples.knowledge.agents:Planner # one agent
python -m reactifact graph examples.knowledge.agents --check --seed UserQuery --terminal Answer
reactifact contracts examples.knowledge.agents          # Markdown contracts
reactifact contracts examples.knowledge.agents --format json
python -m reactifact context examples/knowledge/sessions/sessions.sqlite3
python -m reactifact trace traces.db [run_id]
reactifact trace traces.db [run_id] --wiring app.pipeline:pipeline
reactifact trace --dsn postgresql://... [run_id] --wiring app.pipeline:pipeline
reactifact trace --dsn postgresql://... --scope tenant-a
reactifact check app.pipeline:pipeline --scenarios app.scenarios
reactifact daemon app.pipeline:pipeline --seed app.seeds:next_tick --interval 60
reactifact new agent my-agent
reactifact dev app.main:app
reactifact demo --web
```

- `validate`, `graph --check` and `check` read `[tool.reactifact]` from
  `pyproject.toml` (`agents`, `seeds`, `terminal`, `budget`, `scenarios`,
  `evals`, `overall`, `gates`) when the matching flags are absent; flags win.
- `check` is the quality gate: static contracts, any number of `@scenario`
  modules and an optional `Dataset` eval against a `Pipeline` (`--gate
  KEY=VALUE`, `--overall`); it exits non-zero when a stage fails.
- `daemon` runs a `Pipeline` on an interval (`--seed module:fn` seeds each
  tick); `new agent` writes a minimal one-file pipeline; `dev` boots an ASGI
  app with reload and prints the app/`/contracts`/`/traces` URLs; `demo --web`
  serves the no-key demo in a browser.
- `graph` discovers module-level `Group` (or legacy `Group`) instances and
  takes a single one via `module:Attr`, then prints the
  blueprint. With `--check` it
  runs `validate_contracts` instead: unknown inputs are errors (exit 1), dead
  outputs/unreachable/cycles are warnings; `--seed TYPE`/`--terminal TYPE` are
  repeatable.
- `contracts` prints the declared surface (steps, reads/produces, tools,
  timeout/retry) as Markdown or JSON; no run and no LLM.
- `context` reads a saved session from a KV backend (file directory or
  SQLite) and prints its provenance graph; `--session` picks a session,
  `--limit` caps the number of artifacts.
- `trace` reads a run from a `TraceStore` db (default: the latest run).

## In the dashboard

Apps can also mount the same contracts as a page with
`reactifact.contracts.web.create_contracts_router(agents)` — `/contracts` (HTML), `/api/contracts`
(JSON) and `/contracts.md` (Markdown). It is opt-in and supports Basic auth.

The run page (`/traces/<run_id>`) renders the trace diagram live via Mermaid,
with a `copy` button and the source in a collapsible `<pre>`; if the browser is
offline (no Mermaid JS), it degrades to showing the source text.