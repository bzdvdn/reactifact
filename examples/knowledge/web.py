"""FastAPI + SSE for a knowledge chat (multi-source assistant, CTXSPACE).

The text corpus is indexed through `reactifact.knowledge` (see `index.py`); the
web app also mounts the trace dashboard (`/traces`) and the knowledge ingestion
status page (`/knowledge/`). The wiring and domain hooks live in
`examples/knowledge/assistant.py`; this file only adds HTTP concerns.

The transport is the canonical reactifact chat contract (owned by
`reactifact.chat` + the router in `reactifact.web`):

  event: session  — session id
  event: status   — progress («Searching for info…», «Found N…», «Assembling the answer…»)
  event: message  — terminal reply {reply, waiting, sources}

Run:  .venv/bin/python examples/knowledge/web.py
"""

from __future__ import annotations

import logging
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.knowledge.assistant import _UNSET, build_assistant, build_llm
from examples.knowledge.index import build_backend
from examples.knowledge.models import Answer, UserQuery
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend
from reactifact.contracts.web import create_contracts_router
from reactifact.knowledge.web import create_knowledge_router
from reactifact.tracing import TraceColumn, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

logger = logging.getLogger(__name__)


def create_app(
    db: Any = None, llm: Any = _UNSET, store_dir: str | None = None
) -> FastAPI:
    """App factory. `llm` and `store_dir` are for tests; the default resolves
    providers from .env (OpenRouter·DeepSeek for chat). `db` is kept for CLI
    compatibility."""
    base = Path(store_dir) if store_dir else ROOT
    active_llm = build_llm() if llm is _UNSET else llm
    backend = build_backend(data_dir=base / ".knowledge")
    trace_store = TraceStore(str(base / "traces.db"))
    store = SessionStore(FileKVBackend(str(base / "sessions")))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        try:
            await backend.ensure_ready()
        except Exception:  # noqa: BLE001 — keep the demo UI available
            logger.exception("knowledge ingestion failed")
        yield
        await backend.aclose()

    app = FastAPI(title="knowledge-ai (reactifact)", lifespan=lifespan)
    assistant = build_assistant(
        store=store,
        llm=active_llm,
        backend=backend,
        trace_store=trace_store,
    )
    app.include_router(
        create_trace_router(
            trace_store,
            columns=[
                TraceColumn(
                    label="Question",
                    type=UserQuery,
                    field="text",
                    direction="read",
                    scope="session",
                ),
                TraceColumn(
                    label="Answer",
                    type=Answer,
                    field="text",
                    scope="session",
                ),
                TraceColumn(
                    label="Sources",
                    type=Answer,
                    field="sources",
                    scope="session",
                ),
            ],
        )
    )
    app.include_router(
        create_knowledge_router(
            backend.docstore,
            index=backend.pipeline.index,
        ),
        prefix="/knowledge",
    )
    app.include_router(create_chat_router(assistant))
    app.include_router(
        create_contracts_router(
            assistant.pipeline.bindings, title="knowledge-ai contracts"
        )
    )

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "examples.knowledge.web:create_app", factory=True, host="127.0.0.1", port=8000
    )
