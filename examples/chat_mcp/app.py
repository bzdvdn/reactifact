"""One FastAPI app with a chat flow and an MCP server, traced separately.

    .venv/bin/python -m examples.chat_mcp.app
    open http://127.0.0.1:8000

This module only assembles transports. The domain lives in `catalog.py`, the
chat flow in `chat.py`, MCP tools/server in `tools.py`/`mcp_server.py`, and
the trace scopes/policy/dashboards in `tracing.py`.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

if __package__ in (None, ""):  # run as a script — add the repo root to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from reactifact.tracing import Tracer, TraceStore
from reactifact.web import create_chat_router
from starlette.routing import Route

from .chat import build_chat
from .mcp_server import build_mcp_http_app, build_mcp_server
from .models import ChatTurnRequest
from .tracing import mount_trace_dashboards

ROOT = Path(__file__).resolve().parent


def create_app(*, store_dir: str | Path | None = None) -> FastAPI:
    """Builds the chat + MCP app. `store_dir` lets tests use a temp directory."""
    directory = Path(store_dir) if store_dir else ROOT / ".reactifact"
    directory.mkdir(parents=True, exist_ok=True)
    trace_store = TraceStore(str(directory / "traces.db"))
    tracer = Tracer(store=trace_store)

    chat = build_chat(session_db=directory / "sessions.db", tracer=tracer)
    mcp_server = build_mcp_server(tracer)
    mcp_http_app = build_mcp_http_app(mcp_server)
    mcp_endpoint = next(
        route.endpoint
        for route in mcp_http_app.routes
        if getattr(route, "path", None) == "/"
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
        # The MCP streamable-HTTP session manager runs with its own lifespan;
        # driving it here starts/stops it with the parent FastAPI app.
        async with mcp_http_app.router.lifespan_context(mcp_http_app):
            yield

    app = FastAPI(title="Chat + MCP — reactifact", lifespan=lifespan)
    app.state.trace_store = trace_store
    app.state.chat = chat
    app.state.mcp_server = mcp_server

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return (
            "<h1>Chat + MCP — reactifact</h1>"
            "<ul>"
            '<li><a href="/dashboards/chat/traces">chat trace dashboard</a></li>'
            '<li><a href="/dashboards/mcp/traces">MCP trace dashboard</a></li>'
            "</ul>"
        )

    @app.post("/api/chat")
    async def chat_turn(body: ChatTurnRequest) -> dict[str, str]:
        result = await chat.invoke(body.message, session_id=body.session_id)
        return {
            "session_id": body.session_id,
            "reply": str(result.get("reply", "")),
        }

    # Canonical chat contract (SSE /api/chat/stream, /api/runs, /api/health).
    app.include_router(create_chat_router(chat))

    # Same process, same TraceStore, two dashboards with their own scope,
    # columns and browser preference namespace.
    mount_trace_dashboards(app, trace_store)

    # Raw ASGI route at exactly `/mcp` (same shape as an app that mounts the
    # MCP endpoint alongside its own HTTP routes).
    app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint))
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=8000, reload=False)
