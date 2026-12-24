# starter_app — a copy-pasteable app over typed Flows

One FastAPI process covering the shapes most apps start with, so you can clone
it, run it, and then swap the domain. Every endpoint runs a normal
`Application` over explicit `Flow`/node/port wiring — no separate facade:

| endpoint | case | wiring |
| --- | --- | --- |
| `POST /api/ask {mode:"agent"}` | one structured LLM call | `recipes.llm_step` on `STRUCTURED_FLOW` |
| `POST /api/ask {mode:"rag"}` | retrieval over `knowledge/`, with citations | explicit search → resolve → answer nodes (`RAG_FLOW`, `agents/rag.py`) |
| `POST /api/ask {mode:"tools"}` | an LLM that can call `add()` | `create_tool_agent` in `TOOLS_FLOW` |
| `POST /api/chat` | session-persisted assistant | `CHAT_FLOW` + `Application.chat()` |
| `GET /traces` | trace dashboard for every run above | `reactifact.tracing` |
| `GET /api/ready` | readiness: in-flight turns (`active_runs()`) | `reactifact.runtime` |

There's a tiny UI at `/` (plain HTML, no build step).

## Run

```bash
uv sync --extra web
.venv/bin/python -m examples.starter_app.app
# open http://127.0.0.1:8000
```

Works with **no key** — offline/deterministic honest fallbacks; `rag` still
answers from `knowledge/` and cites the file. For real LLM calls, copy
`.env.example` to `.env` and set one provider:

```bash
cp examples/starter_app/.env.example examples/starter_app/.env
# OpenRouter:            OPENROUTER_API_KEY=sk-or-...
# or OpenAI-compatible:  OPENAI_BASE_URL=https://api.openai.com/v1 + OPENAI_API_KEY
```

`from_env()` tries OpenRouter first, then `OPENAI_BASE_URL` (OpenAI, vLLM,
Ollama, …); with neither set it returns `None`, which every helper treats as an
honest fallback rather than a crash. `GET /api/provider` tells you which mode
you're in.

**Correlated logs** are one env var away — the lifespan calls
`configure_logging()` when `LOG_LEVEL` is set:

```bash
LOG_LEVEL=INFO .venv/bin/python -m examples.starter_app.app   # human-readable
LOG_LEVEL=DEBUG LOG_JSON=1 .venv/bin/python -m examples.starter_app.app  # JSON
```

Turn records carry `run_id`/`session_id`/`request_id`, with `generation` and
`agent` on the work they describe; app logs from `get_logger(__name__)` use the
same handler. `GET /api/ready` reports how many turns are in flight
(`active_runs()`), so an orchestrator can drain before shutdown.

## What to keep when you copy it

- `app.py` — the wiring: provider → `Tracer(TraceStore(...))` → the four
  `Application`s → the FastAPI routes. Replace the domain (prompts,
  `knowledge/`, tools), keep the edges.
- `agents/` — `structured.py` (`STRUCTURED_FLOW` with `llm_step`), `rag.py`
  (`RAG_FLOW`: search → resolve → answer), `tools.py` (`TOOLS_FLOW` with
  `create_tool_agent`) and `chat.py` (`CHAT_FLOW`); `app.py` compiles each Flow
  with `.compile(...)` and opens the web chat with `app.chat(...)`.
- `tools.py` — the `add` tool used by the tools case.
- `models.py` — your wire/artifact models.
- `.env` handling and the `/traces` mount are the two things people forget.

## curl it

```bash
curl -s localhost:8000/api/provider
curl -s localhost:8000/api/ask -H 'content-type: application/json' \
  -d '{"mode":"rag","question":"how do refunds work?"}'
curl -s localhost:8000/api/chat -H 'content-type: application/json' \
  -d '{"message":"hello","session_id":"demo"}'
```

## Structure

```
starter_app/
├── knowledge/         # your docs (RAG corpus)
├── web/index.html     # tiny no-build UI
├── agents/
│   ├── __init__.py    # exports CHAT_FLOW/chat helpers
│   ├── chat.py        # Flow: Question -> ChatReply
│   ├── rag.py         # Flow: search -> resolve -> answer
│   ├── structured.py  # Flow: llm_step
│   └── tools.py       # Flow: create_tool_agent
├── tools.py           # add() for the tools case
├── models.py          # AskRequest/AskResponse/Chat… + AnswerBody/ChatReply
├── app.py             # create_app(...) + the 4 endpoints + traces
├── .env.example
└── README.md
```

## See also

- `docs/en/quickstart.md` §0 — the `llm_step` recipe behind the agent endpoint.
- `docs/en/recipes.md` — `llm_step`, `fan_out_sources`, `materialize_doc` and
  the other composable building blocks used here.
- `examples/devops`, `examples/knowledge` — fuller apps on the same chat/trace
  contract, with HITL and richer agents.
- `reactifact.quick` — legacy compatibility facade; new code should use
  `Flow` nodes/ports (`flow.node(...)`) and `recipes`.
