"""starter_app — a copy-pasteable app over four typed pipelines.

One FastAPI process you can clone and run, covering the shapes most apps start
with — all wired through ordinary `Pipeline`/`Application` objects:

- **agent**  — `POST /api/ask {mode:"agent"}` `recipes.llm_step`
- **rag**    — `POST /api/ask {mode:"rag"}` explicit search → resolve → answer
- **tools**  — `POST /api/ask {mode:"tools"}` `ToolUseGroup` with the `add` tool
- **chat**   — `POST /api/chat` a session-persisted `Chat`
- plus a **trace dashboard** at `/traces` for every run above.

**Provider selection** is `reactifact.providers.from_env()`, so the same code
runs three ways with no edits:

- no key          → offline / deterministic honest fallbacks
- `OPENROUTER_API_KEY`      → OpenRouter
- `OPENAI_BASE_URL` (+ `OPENAI_API_KEY`, `OPENAI_MODEL`) → any OpenAI-compatible
  endpoint (OpenAI, a local vLLM/Ollama, …)

Copy `app.py` + `models.py` + `knowledge/` + `web/` and change the domain; the
wiring is what you keep.

Run:  .venv/bin/python -m examples.starter_app.app
      # then open http://127.0.0.1:8000  (UI) and http://127.0.0.1:8000/traces
"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script — add the repo root to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.starter_app.agents import CHAT_PIPELINE, OFFLINE_REPLY
from examples.starter_app.agents.rag import RAG_PIPELINE
from examples.starter_app.agents.structured import STRUCTURED_PIPELINE
from examples.starter_app.agents.tools import TOOLS_PIPELINE
from examples.starter_app.models import (
    AnswerBody,
    AskRequest,
    AskResponse,
    ChatRequest,
    ChatResponse,
    Doc,
    Question,
    RagAnswer,
)
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from reactifact import (
    LLMProvider,
    RunConfig,
    RuntimeResources,
    configure_logging,
)
from reactifact.recipes import keyword_score
from reactifact.runtime import active_runs
from reactifact.sources import FileSystemSource
from reactifact.tools.use import ToolAnswer
from reactifact.tracing import Tracer, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _from_env() -> LLMProvider | None:
    from reactifact.providers import from_env

    return from_env()


def create_app(
    *,
    store_dir: str | Path | None = None,
    llm: LLMProvider | None = None,
) -> FastAPI:
    """Builds the app. `llm`/`store_dir` are for tests; by default the provider
    comes from the environment and state lives under this example's directory."""
    directory = Path(store_dir) if store_dir else ROOT
    provider = llm if llm is not None else _from_env()
    trace_store = TraceStore(str(directory / "traces.db"))
    tracer = Tracer(store=trace_store)

    structured_agent = STRUCTURED_PIPELINE.to_application(
        config=RunConfig(resources=RuntimeResources(llm=provider), tracer=tracer),
    )
    rag_app = RAG_PIPELINE.to_application(
        config=RunConfig(
            resources=RuntimeResources(
                llm=provider,
                sources={
                    "docs": FileSystemSource(
                        str(ROOT / "knowledge"),
                        source_id="docs",
                        scorer=lambda text, query: keyword_score(
                            text, query, fold_plurals=True
                        ),
                    )
                },
            ),
            tracer=tracer,
        ),
    )
    tools_app = TOOLS_PIPELINE.to_application(
        config=RunConfig(resources=RuntimeResources(llm=provider), tracer=tracer),
    )
    chat_app = CHAT_PIPELINE.to_application(
        config=RunConfig(resources=RuntimeResources(llm=provider), tracer=tracer),
    )
    chat_agent_instance = chat_app.chat(store=str(directory / "sessions"))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        # `LOG_LEVEL=INFO .venv/bin/python -m examples.starter_app.app` prints
        # correlated logs (run_id/session_id/agent) under `reactifact.*`.
        # `LOG_JSON=1` switches to one JSON object per line.
        level = os.environ.get("LOG_LEVEL")
        if level:
            configure_logging(level=level, json=os.environ.get("LOG_JSON") == "1")
        yield
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            await aclose()

    app = FastAPI(title="reactifact starter app", lifespan=lifespan)
    app.state.provider = provider

    @app.get("/api/provider")
    async def provider_info() -> dict[str, Any]:
        if provider is None:
            return {"provider": None, "mode": "offline"}
        return {"provider": type(provider).__name__, "mode": "model"}

    @app.get("/api/ready")
    async def ready() -> dict[str, Any]:
        # Readiness, not liveness: how many turns this process is running right
        # now (`reactifact.runtime.active_runs`). An orchestrator drains when
        # this is non-zero; the canonical chat `/api/health` stays a plain liveness.
        return {"ok": True, "in_flight": len(active_runs())}

    @app.post("/api/ask", response_model=AskResponse)
    async def ask(req: AskRequest) -> AskResponse:
        if req.mode == "agent":
            agent_result = await structured_agent.arun(Question(text=req.question))
            body = agent_result.context.latest(AnswerBody)
            return AskResponse(
                mode="agent", text=body.data.text if body else OFFLINE_REPLY
            )
        if req.mode == "rag":
            rag_result = await rag_app.arun(Question(text=req.question))
            rag_answer = rag_result.context.latest(RagAnswer)
            if rag_answer is not None:
                return AskResponse(
                    mode="rag",
                    text=rag_answer.data.text,
                    sources=rag_answer.data.sources,
                )
            # No provider: the pipeline still retrieved and materialized the
            # documents — answer with the passages themselves, still cited.
            docs = rag_result.context.list_artifacts(Doc)
            if docs:
                return AskResponse(
                    mode="rag",
                    text="\n\n".join(d.data.text.strip() for d in docs[:3]),
                    sources=[d.data.locator for d in docs],
                )
            return AskResponse(mode="rag", text=OFFLINE_REPLY)
        tools_result = await tools_app.arun(Question(text=req.question))
        answer = tools_result.context.latest(ToolAnswer)
        return AskResponse(
            mode="tools",
            text=answer.data.text if answer is not None else OFFLINE_REPLY,
        )

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        result = await chat_agent_instance.invoke(
            req.message, session_id=req.session_id
        )
        return ChatResponse(
            session_id=req.session_id, reply=str(result.get("reply", ""))
        )

    # canonical chat contract (SSE /api/chat/stream, /api/runs, /api/health)
    app.include_router(create_chat_router(chat_agent_instance))
    app.include_router(
        create_trace_router(
            trace_store,
            username=os.environ.get("TRACE_USER") or None,
            password=os.environ.get("TRACE_PASSWORD") or None,
        )
    )

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "examples.starter_app.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=8000,
    )
