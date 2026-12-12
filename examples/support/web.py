"""Northstar Support web app: chat + decision context + trace inspector.

    .venv/bin/python -m examples.support.web
    open http://127.0.0.1:8000

The UI is a thin client over the canonical chat contract (`/api/chat/stream`);
`/traces` and `/contracts` are the framework's own inspectors. The domain logic
lives in `pipeline.py`/`steps.py`; this module only mounts transports.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from reactifact import SessionStore
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.contracts.web import create_contracts_router
from reactifact.tracing import TraceColumn, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router

from examples.support.models import Decision, Order, Question, Reply
from examples.support.pipeline import PIPELINE, build_chat, build_llm

ROOT = Path(__file__).resolve().parent


def create_app(
    *,
    store_dir: str | Path | None = None,
    llm: Any | None = None,
) -> FastAPI:
    base = Path(store_dir) if store_dir else ROOT / ".reactifact"
    base.mkdir(parents=True, exist_ok=True)
    store = SessionStore(SQLiteKVBackend(str(base / "sessions.db")))
    trace_store = TraceStore(str(base / "traces.db"))
    chat = build_chat(
        store=store,
        llm=llm if llm is not None else build_llm(),
        trace_store=trace_store,
    )

    app = FastAPI(title="Northstar Support — reactifact")
    app.include_router(
        create_trace_router(
            trace_store,
            columns=[
                TraceColumn(
                    label="Question",
                    type=Question,
                    field="text",
                    direction="read",
                    index=0,
                    scope="session",
                ),
                TraceColumn(
                    label="Order",
                    type=Order,
                    field="order_id",
                    direction="write",
                ),
                TraceColumn(
                    label="Refund",
                    type=Decision,
                    field="amount",
                    direction="write",
                ),
                TraceColumn(
                    label="Status",
                    type=Decision,
                    field="reason",
                    direction="write",
                ),
                TraceColumn(
                    label="Reply",
                    type=Reply,
                    field="text",
                    direction="write",
                    scope="session",
                ),
            ],
        )
    )
    app.include_router(create_chat_router(chat))
    app.include_router(
        create_contracts_router(
            PIPELINE.groups,
            title="Northstar Support — contracts",
        )
    )

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("examples.support.web:app", host="127.0.0.1", port=8000, reload=False)
