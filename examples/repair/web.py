"""FastAPI + SSE backend for the repair assistant (CTXSPACE).

A port of REPAIR_AI_CHAT (LangGraph) — to compare the pipeline and its effect
head-to-head. The transport is the canonical reactifact chat contract
(`reactifact.chat` + `reactifact.web` router); the domain twist is the HITL
approval gate: a pending `approval` question → `waiting: true` instead of a
reply. The wiring and domain hooks live in `examples/repair/assistant.py`.

Run:  .venv/bin/python examples/repair/web.py
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):  # run as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.repair.assistant import build_assistant, build_llm
from examples.repair.models import ChatReply, Project, UserMsg
from fastapi import FastAPI, Response
from fastapi.staticfiles import StaticFiles
from reactifact import SessionStore
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.contracts.web import create_contracts_router
from reactifact.tracing import TraceColumn, Tracer, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router

load_dotenv()

ROOT = Path(__file__).resolve().parent


def create_app(db=None, llm=None, store_dir: str | None = None) -> FastAPI:
    """Application factory. `llm` and `store_dir` are for tests; by default the
    providers come from .env (OpenRouter·DeepSeek for chat)."""
    active_llm = llm if llm is not None else build_llm()
    db_dir = Path(store_dir) if store_dir else ROOT / "sessions"
    db_dir.mkdir(parents=True, exist_ok=True)
    # SQLite implements AppendBackend: a turn appends its commits to the
    # session instead of rewriting the whole Context.
    store = SessionStore(SQLiteKVBackend(str(db_dir / "sessions.db")))
    trace_store = TraceStore(
        str(db_dir / "traces.db") if store_dir else str(ROOT / "traces.db")
    )

    assistant = build_assistant(
        store=store,
        llm=active_llm,
        tracer=Tracer(store=trace_store),
    )

    app = FastAPI(title="repair-ai (reactifact)")
    app.include_router(
        create_trace_router(
            trace_store,
            # The same configurable columns as devops, tuned to the repair flow:
            # the user's question (session-scoped), the stage this run reached,
            # a pending HITL approval question, and the session's final reply.
            columns=[
                TraceColumn(
                    label="Question",
                    agent="repair_flow",
                    type=UserMsg,
                    field="text",
                    direction="read",
                    scope="session",
                ),
                TraceColumn(
                    label="Stage",
                    agent="repair_flow",
                    type=Project,
                    field="stage",
                    direction="write",
                ),
                TraceColumn(label="Pending", type="PendingQuestion", field="question"),
                TraceColumn(
                    label="Answer",
                    type=ChatReply,
                    field="text",
                    scope="session",
                ),
            ],
        )
    )
    app.include_router(create_chat_router(assistant))
    app.include_router(
        create_contracts_router(
            assistant.pipeline.bindings, title="repair-ai contracts"
        )
    )

    @app.get("/api/runs/{session_id}/estimate.csv")
    async def estimate_csv(session_id: str) -> Response:
        """The approved plan + estimate as a CSV worksheet (Excel-ready, §58)."""
        from examples.repair.services.estimate import estimate_to_csv

        session = await store.open(session_id)
        context = session.context if session.loaded else None
        project = (
            context.list_artifacts(Project)[0].data
            if context is not None and context.list_artifacts(Project)
            else None
        )
        if project is None or project.estimate is None:
            return Response(status_code=404)
        return Response(
            content=estimate_to_csv(project),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="smeta.csv"',
            },
        )

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "examples.repair.web:create_app", factory=True, host="127.0.0.1", port=8000
    )
