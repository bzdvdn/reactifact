"""FastAPI + SSE for the devops assistant (k8s / GitLab / Ansible).

The transport is the canonical reactifact chat contract (`reactifact.chat` +
`reactifact.web` router). The wiring and domain hooks live in
`examples/devops/assistant.py`; this file only adds HTTP concerns. The one
domain twist: when an agent waits for clarification (HITL), the next user
message is an *answer* — `create_message` resumes the pending question instead
of appending a new artifact.

Run:  .venv/bin/python examples/devops/web.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # running as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.devops.assistant import build_assistant, build_llm
from examples.devops.models import ChatReply, UserMsg
from examples.devops.online_eval import build_evaluator
from examples.devops.policy import PRINCIPALS, user_from_request
from examples.devops.resources import build_resources
from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend
from reactifact.contracts.web import create_contracts_router
from reactifact.eval import create_online_eval_router
from reactifact.tracing import TraceColumn, Tracer, TraceStore
from reactifact.tracing.web import create_trace_router
from reactifact.web import create_chat_router

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _request_user(request: Request) -> dict[str, str]:
    """Demo identity from `X-User` (default admin1); demo-authn only."""
    user = request.headers.get("X-User") or "admin1"
    if user not in PRINCIPALS:
        raise HTTPException(
            status_code=401,
            detail=f"unknown devops user {user!r}",
            headers={"X-Allowed-Users": ", ".join(sorted(PRINCIPALS))},
        )
    return {"user": user}


def create_app(
    db: Any = None, llm: Any = None, store_dir: str | None = None
) -> FastAPI:
    """App factory. `llm` and `store_dir` — for tests; by default the
    providers come from .env (OpenRouter·DeepSeek)."""
    active_llm = llm if llm is not None else build_llm()
    store = SessionStore(
        FileKVBackend(str(Path(store_dir) if store_dir else ROOT / "sessions"))
    )
    trace_store = TraceStore(
        str(Path(store_dir) / "traces.db") if store_dir else str(ROOT / "traces.db")
    )

    assistant = build_assistant(
        store=store,
        tracer=Tracer(store=trace_store),
        resources=lambda ctx: build_resources(
            active_llm,
            user_from_request(ctx.request),
            Path(store_dir) / "memory" if store_dir else None,
        ),
    )

    app = FastAPI(title="devops-ai (reactifact)")
    app.include_router(
        create_trace_router(
            trace_store,
            # Show the user's question and the reply as columns in the traces
            # table. `related_run` follows a HITL answer back to the ask run,
            # so the exchange's Question is visible on both the ask and resume
            # rows; `event_artifact` ignores historical UserMsg reads.
            columns=[
                TraceColumn(
                    label="Question",
                    agent="route",
                    type=UserMsg,
                    field="text",
                    direction="read",
                    event_artifact=True,
                    scope="related_run",
                    follow="resumed_question",
                ),
                # The clarify question a HITL agent *asked* in this run (if
                # any). `direction="write"` excludes the later resume run,
                # which reads the same PendingQuestion while answering it.
                TraceColumn(
                    label="Pending",
                    type="PendingQuestion",
                    field="question",
                    direction="write",
                ),
                # The user's answer to the pending question, visible on both
                # rows: the ask row follows the answered run forward, while the
                # answer row already reads the resolved PendingQuestion.
                TraceColumn(
                    label="User reply",
                    type="PendingQuestion",
                    field="resolution",
                    direction="read",
                    scope="related_run",
                    follow="answered_question",
                ),
                TraceColumn(
                    label="Answer",
                    type=ChatReply,
                    field="text",
                    scope="session",
                ),
            ],
            username=os.environ.get("TRACE_USER") or None,
            password=os.environ.get("TRACE_PASSWORD") or None,
        )
    )
    app.include_router(create_chat_router(assistant, request_factory=_request_user))
    app.include_router(
        create_contracts_router(
            assistant.pipeline.groups,
            title="devops-ai contracts",
            username=os.environ.get("TRACE_USER") or None,
            password=os.environ.get("TRACE_PASSWORD") or None,
        )
    )
    # Quality monitoring over the same store: POST /api/evals/run scores the
    # latest traces with examples/devops/online_eval.py, tagging them eval /
    # eval:failed. The trace dashboard above then shows the results.
    app.include_router(create_online_eval_router(build_evaluator(trace_store)))

    @app.get("/health", include_in_schema=False)
    async def health() -> dict[str, bool]:
        """Liveness probe for local/container runs."""
        return {"ok": True}

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "examples.devops.web:create_app", factory=True, host="127.0.0.1", port=8000
    )
