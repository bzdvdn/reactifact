# workspaces — two LLM domains, one process, one trace store

A reference app for the `workspace_id` / scoped-trace feature. It mounts two
independent `Application`s under URL prefixes, records both in the same trace
store, and gives each domain its own dashboard.

```
/research            research chat UI            (LLM, one typed step)
/research/api/...    chat SSE + history + health
/research/traces     only runs with scope="research"
/research/contracts  the research pipeline contract

/ops                 ops chat UI                 (devops HITL/tool assistant)
/ops/api/...
/ops/traces          only runs with scope="ops"
/ops/contracts

/admin/traces        all scopes (optional, Basic auth)
```

## Run

```bash
cp examples/workspaces/.env.example examples/workspaces/.env
# put OPENROUTER_API_KEY (or OPENAI_BASE_URL/OPENAI_API_KEY/OPENAI_MODEL) there

.venv/bin/python -m examples.workspaces.web
# open http://127.0.0.1:8000
```

Without an LLM key both workspaces still run and answer honestly ("No model is
configured") — the routing, sessions, traces and scoping are real.

Set `TRACE_USER`/`TRACE_PASSWORD` to enable `/admin/traces` and `/admin/api/traces`
(HTTP Basic). Leave them unset to keep the admin surface off.

## Postgres traces

Set `TRACES_DSN` and the same app writes to `PostgresStore`:

```bash
TRACES_DSN=postgresql://postgres:postgres@127.0.0.1:5432/reactifact_traces \
  .venv/bin/python -m examples.workspaces.web
```

The scoped dashboards and admin view are backend-agnostic; only the store
implementation changes. `PostgresStore` opens a short-lived connection per
operation, so there is no file handle to close.

## What to copy

- `examples/workspaces/web.py` — composition: two `Application`s, one
  `TraceStore`, two `Workspace(prefix, app, chat=..., workspace_id=...)`
  entries, `create_workspace_app(...)`, optional `AdminRoutes`.
- `examples/workspaces/research.py` — the minimal LLM workspace (one step,
  one chat, `RunConfig(workspace_id=...)`).
- `examples/devops/assistant.py` — the full tool/HITL workspace reused here
  (`workspace_id="ops"`).

The key rule: **one `Application` is one workspace**. Its `workspace_id` is
stamped on every run, so a shared store can serve several domains without
mixing their dashboards. If one application ever serves several tenants, leave
`workspace_id` empty and set `request["workspace_id"]` per turn instead.
