# FastAPI chat over reactifact

A production-shaped starting point for a **web chat app**: FastAPI,
authenticated sessions, SSE, traces, settings-driven budgets and one explicit
LLM profile.

> reactifact core stays headless. This project opts into FastAPI itself via
> `reactifact[web]`; installing reactifact alone does **not** install FastAPI.

## Quick start

```bash
uv sync
cp .env.example .env
# set APP_AUTH_TOKEN and, optionally, an LLM profile
uv run reactifact dev
```

No LLM profile is a valid offline mode: the app starts, the SSE contract works,
and the assistant returns the honest fallback instead of guessing.

## Canonical wiring

There is one pipeline object per app, and the same object feeds the runtime and
the contracts page:

```python
pipeline = Pipeline(seed_type=UserQuery, answer_type=Answer, name="chat")
pipeline.on(UserQuery, answer, name="answer", timeout=timeout)
app = pipeline.to_application(config=run_config)

create_contracts_router(pipeline.describe())
```

`pipeline.on` is the single-step form; use `Group`/`pipeline.mount` only when
several steps share a wake contract or policy. The module-level `pipeline` in
`app/agent/pipeline.py` exists for the CLI, not for runtime use.

## Inspect and gate

```bash
uv run reactifact validate app.agent.pipeline:pipeline --strict
uv run reactifact contracts app.agent.pipeline:pipeline --format table
uv run reactifact contracts app.agent.pipeline:pipeline --snapshot wiring.json
uv run reactifact trace data/traces.db --wiring app.agent.pipeline:pipeline
```

The `/contracts` page is mounted behind the same auth and is built from
`pipeline.describe()` — it cannot drift from the chat runtime.

## What is in the box

```text
app/
  main.py              # create_app + lifespan
  config.py            # Settings: budgets, LLM profile, stores, auth, chat
  llm.py               # LLMSpec from the llm_* profile
  security.py          # demo bearer auth + session key scoping
  bootstrap.py         # stores, Budget, ChatMemory, assistant
  api/
    deps.py            # get_assistant
    routes/chat.py     # POST /api/chat/stream, GET history, DELETE session
  models.py            # UserQuery, Answer, AnswerBody, User
  agent/
    prompts.py         # prompts live outside steps
    steps/answer.py    # one typed @step: query -> Ensure(Answer)
    resources.py       # per-turn RuntimeResources + principal/authz
    pipeline.py        # build_pipeline, module-level pipeline, Chat facade
tests/
  conftest.py          # TestClient, settings, auth headers
  test_chat_sse.py     # SSE + history + 401 + contracts auth
  test_auth_sessions.py # one user cannot read/clear another's session
  test_settings.py     # profile inference, budget/RunConfig, prod checks
```

## LLM profile

One profile, no preset table:

```dotenv
APP_LLM_BASE_URL=https://openrouter.ai/api/v1
APP_LLM_MODEL=<provider/model>
APP_LLM_API_KEY=<key>
```

`APP_LLM_PROVIDER` is optional: `openrouter` and `ollama` are inferred from the
base URL, anything else is treated as an OpenAI-compatible endpoint. `ollama`
needs no key. Leave base URL and model empty to stay offline.

Other profile knobs: `APP_LLM_TIMEOUT_SECONDS`, `APP_LLM_MAX_TOKENS`,
`APP_LLM_TEMPERATURE`, `APP_LLM_PROXY`, `APP_LLM_RETRY_ATTEMPTS`. `llm.py`
maps them through `LLMSpec.from_mapping(..., prefix="llm_")`, so the provider
selection, auth and defaults stay in `reactifact.providers`; the template only
owns configuration and lifecycle.

## Settings first

Every budget, provider and chat knob comes from `app/config.py`; there is no
hardcoded `Budget(...)` or vendor model in the wiring.
`build_run_config(settings, trace_store)` maps settings to a `RunConfig`
(budget, tracer, chat concurrency), which `Chat` receives as `config=`.

Key groups:

- **LLM**: base URL, model, API key, timeout/retries, proxy, max tokens.
- **Budget** (per turn): `APP_BUDGET_MAX_RUNS`, `..._MAX_SECONDS`,
  `..._MAX_TOOL_CALLS`, `..._MAX_TOKENS`, `..._MAX_COST`.
- **Chat**: concurrency, `ChatMemory` window/commit compaction, save policy,
  `APP_CONTRACTS_ENABLED` for `/contracts`.
- **Stores**: `APP_SESSION_BACKEND` (`memory|file|sqlite|postgres`),
  `APP_TRACE_BACKEND=sqlite`.

`Settings.validate_runtime()` fails fast on a missing auth token, a partial LLM
profile, a configured profile without an API key, or in-memory sessions in
production.

## Auth and session ownership

`security.py` is a **demo bearer token**, not real auth. Replace
`get_current_user` with JWT/OIDC and keep `scope_session`:

```python
ref = scope_session(user, body.session_id)
# ref.client_id  → returned to the UI in the SSE session frame
# ref.storage_id → assistant.stream/history/delete
```

This prevents a logged-in user from reading or deleting another user's session
by reusing its client id. The template's tests cover exactly that case.

## Resource ownership

`build_resources` creates per-turn `RuntimeResources` (a fresh LLM per turn).
`Chat` closes `llm`/`embedder` after the turn. The trace store and session
backend are app-owned and closed by `lifespan`; other DB/Qdrant/custom clients
belong there too, not in `build_resources`.

The template is single-process by design. If you add an in-process refresh or
outbox worker, keep it in `lifespan` and document the single-replica
constraint. For heavy ingestion, use an external worker/queue.

## Tests

```bash
uv run pytest -q
uv run ruff check app tests
uv run mypy
```

Docker is included for a minimal deployment image; set secrets through the
environment (never bake `.env` into the image).
