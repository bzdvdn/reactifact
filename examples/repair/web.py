"""FastAPI + SSE backend for the repair assistant (CTXSPACE).

A port of REPAIR_AI_CHAT (LangGraph) — to compare the pipeline and its effect
head-to-head. The transport is the canonical reactifact chat contract
(`reactifact.chat` + `reactifact.web` router); the domain twist is the HITL approval
gate: a pending `approval` question → `waiting: true` instead of a reply.

Run:  .venv/bin/python examples/repair/web.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.repair.agents import PIPELINE
from examples.repair.models import ChatReply, Project, UserMsg
from examples.repair.services import Catalog, ImageRenderSettings
from fastapi import FastAPI, Response
from fastapi.staticfiles import StaticFiles
from reactifact import Budget, Chat, Context, RunConfig, RuntimeResources, SessionStore
from reactifact.chat import ChatMemory
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.contracts.web import create_contracts_router
from reactifact.providers import (
    embedder_from_env,
    image_from_env,
    openai_llm,
    openrouter_llm,
)
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.tracing import TraceColumn, Tracer, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router


def build_llm() -> Any | None:
    """Explicit provider for this demo: OpenRouter (default) or a local
    OpenAI-compatible endpoint; `None` when no key is configured → offline."""
    import os

    if os.getenv("OPENROUTER_API_KEY"):
        return openrouter_llm(max_tokens=2048)
    if os.getenv("OPENAI_BASE_URL"):
        return openai_llm(
            base_url=os.getenv("OPENAI_BASE_URL"),
            api_key=os.getenv("OPENAI_API_KEY"),
            model=os.getenv("OPENAI_MODEL"),
            max_tokens=2048,
        )
    return None


load_dotenv()

ROOT = Path(__file__).resolve().parent

FALLBACK_REPLY = "Не удалось обработать запрос. Попробуйте ещё раз."


def _resources(llm) -> RuntimeResources:
    resources = RuntimeResources(llm=llm)
    resources.register(Catalog, Catalog(ROOT / "data" / "price.csv"))
    resources.register(
        ImageRenderSettings,
        ImageRenderSettings(
            provider=image_from_env(),
            out_dir=ROOT / "web" / "assets" / "generated",
        ),
        owned=True,
    )
    embedder = embedder_from_env()
    if embedder is not None:
        resources.embedder = embedder
    return resources


def terminal_reply(ctx: Context, msg_id: str) -> dict:
    """Terminal reply: a pending approval → waiting:true, else the ChatReply."""
    pending = [q for q in ctx.pending_questions() if q.data.kind == "approval"]
    if pending:
        return {"reply": pending[0].data.question, "waiting": True}
    replies = [r for r in ctx.list_artifacts(ChatReply) if r.data.query_id == msg_id]
    reply = max(replies, key=lambda r: r.created_at) if replies else None
    return {
        "reply": reply.data.text if reply else FALLBACK_REPLY,
        "waiting": False,
        "images": reply.data.images if reply else [],
    }


#: The chat thread is two artifact types; `Transcript` merges them by role
#: (the merge/sort/`role` mapping apps otherwise hand-roll).
_TRANSCRIPT = Transcript(
    [
        MessageSpec(UserMsg, "user"),
        MessageSpec(
            ChatReply,
            "assistant",
            meta=lambda reply: {"images": reply.images},
        ),
    ]
)


def session_state(ctx: Context) -> dict:
    projects = ctx.list_artifacts(Project)
    project = projects[0].data if projects else None
    return {
        "messages": _TRANSCRIPT.state(ctx)["messages"],
        "stage": project.stage if project else "",
        "approved": project.approved if project else False,
        "plan": [s.model_dump() for s in project.plan] if project else [],
        "estimate": (
            {
                **project.estimate.model_dump(),
                "budget": project.info.budget,
            }
            if project and project.estimate
            else None
        ),
    }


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

    assistant = Chat(
        store=store,
        pipeline=PIPELINE,
        seed_type=UserMsg,
        reply=terminal_reply,
        session_state=session_state,
        resources=lambda: _resources(active_llm),
        config=RunConfig(
            budget=Budget(max_runs=200),
            max_concurrency=2,
            tracer=lambda: Tracer(store=trace_store),
        ),
        # Bound a long-lived session's commit history (artifacts untouched, so
        # the UserMsg/ChatReply `query_id` correlation stays intact).
        memory=ChatMemory(compact_commits=500),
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
        create_contracts_router(PIPELINE.bindings, title="repair-ai contracts")
    )

    @app.get("/api/runs/{session_id}/estimate.csv")
    async def estimate_csv(session_id: str) -> Response:
        """The approved plan + estimate as a CSV worksheet (Excel-ready, §58)."""
        from examples.repair.models import Project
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
