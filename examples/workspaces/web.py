"""Two domains, one process: `research` and `ops` workspaces + shared traces.

The point of this example is the composition, not a new runtime:

- `research` is a small LLM chat (`examples/workspaces/research.py`);
- `ops` is the full devops HITL/tool assistant (`examples/devops/`);
- both are `Application`s with their own `workspace_id`;
- one `TraceStore` (SQLite by default, Postgres via `TRACES_DSN`) records both,
  and each dashboard is scoped to its workspace.

Run:  .venv/bin/python -m examples.workspaces.web
Open: http://127.0.0.1:8000
"""

from __future__ import annotations

import html
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

if __package__ in (None, ""):  # running as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend
from reactifact.tracing import Tracer, TraceStore
from reactifact.web import AdminRoutes, Workspace, create_workspace_app

from examples.devops.assistant import (
    build_application as build_ops_application,
)
from examples.devops.assistant import (
    build_llm,
)
from examples.devops.assistant import (
    open_assistant as open_ops_assistant,
)
from examples.devops.policy import PRINCIPALS, user_from_request
from examples.devops.resources import build_resources as build_ops_resources
from examples.workspaces.research import (
    build_research_application,
    open_research_assistant,
)

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

WORKSPACES: dict[str, dict[str, Any]] = {
    "research": {
        "prefix": "/research",
        "title": "Research",
        "blurb": "Docs and knowledge questions with citations when available.",
        "chips": [
            "Summarize the architecture decision",
            "What changed in the last release?",
            "Find the auth migration notes",
        ],
    },
    "ops": {
        "prefix": "/ops",
        "title": "Ops",
        "blurb": "k8s / GitLab / Ansible triage with read-only tools and HITL.",
        "chips": [
            "why is a pod in my cluster down?",
            "GitLab pipeline status",
            "which MRs are open for payments?",
        ],
    },
}


def _request_user(request: Request) -> dict[str, str]:
    """Demo identity from `X-User` (default admin1); replace with real auth."""
    user = request.headers.get("X-User") or "admin1"
    if user not in PRINCIPALS:
        raise HTTPException(
            status_code=401,
            detail=f"unknown user {user!r}",
            headers={"X-Allowed-Users": ", ".join(sorted(PRINCIPALS))},
        )
    return {"user": user}


def _trace_store(directory: Path) -> Any:
    """Postgres when `TRACES_DSN` is set, otherwise the zero-ops SQLite store."""
    dsn = os.getenv("TRACES_DSN")
    if dsn:
        from reactifact.tracing.postgres import PostgresStore

        return PostgresStore(dsn)
    return TraceStore(str(directory / "traces.db"))


def _chat_page(workspace: str) -> str:
    config = {
        "id": workspace,
        **WORKSPACES[workspace],
        "base": WORKSPACES[workspace]["prefix"],
    }
    template = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
    return template.replace("__TITLE__", html.escape(config["title"])).replace(
        "__CONFIG__", json.dumps(config)
    )


def _index_page(admin: bool) -> str:
    cards = []
    for workspace, info in WORKSPACES.items():
        prefix = info["prefix"]
        cards.append(
            f"""
            <a class="card" href="{prefix}/">
              <b>{html.escape(info["title"])}</b>
              <span>{html.escape(info["blurb"])}</span>
              <em>scope: {html.escape(workspace)}</em>
            </a>
            <a class="small" href="{prefix}/traces">traces</a>
            <a class="small" href="{prefix}/contracts">contracts</a>
            """
        )
    admin_link = (
        '<a class="small" href="/admin/traces">admin traces (all scopes)</a>'
        if admin
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>reactifact workspaces</title>
<style>
 :root {{ --bg:#10151a; --panel:#182129; --line:#26313c; --fg:#e6edf3;
          --muted:#8b98a5; --acc:#ff9d5c; }}
 body {{ margin:0; background:var(--bg); color:var(--fg);
        font:15px/1.55 system-ui,sans-serif; }}
 main {{ max-width:820px; margin:0 auto; padding:48px 20px; }}
 h1 {{ margin:0 0 6px; }} p {{ color:var(--muted); margin:0 0 24px; }}
 .grid {{ display:grid; gap:14px; }}
 .card {{ display:flex; flex-direction:column; gap:6px; padding:18px;
          border:1px solid var(--line); border-radius:14px; background:var(--panel);
          color:inherit; text-decoration:none; }}
 .card:hover {{ border-color:var(--acc); }}
 .card b {{ color:var(--acc); font-size:17px; }}
 .card span {{ color:var(--fg); }}
 .card em {{ color:var(--muted); font-style:normal; font-size:12.5px; }}
 .small {{ color:var(--acc); font-size:12.5px; text-decoration:none;
           margin-right:14px; }}
</style></head><body><main>
<h1>reactifact workspaces</h1>
<p>Two applications, one process, one trace store, isolated dashboards.</p>
<div class="grid">{"".join(cards)}</div>
<p style="margin-top:24px">{admin_link}</p>
</main></body></html>"""


def create_app(
    *,
    llm: Any = None,
    store_dir: str | Path | None = None,
) -> FastAPI:
    """Factory for tests; by default the provider comes from `.env`."""
    directory = Path(store_dir) if store_dir else ROOT
    provider = llm if llm is not None else build_llm()
    traces = _trace_store(directory)
    tracer = Tracer(sink=traces)

    research_app = build_research_application(
        llm=provider, tracer=tracer, workspace_id="research"
    )
    research_chat = open_research_assistant(
        research_app,
        store=SessionStore(FileKVBackend(str(directory / "sessions" / "research"))),
    )

    ops_app = build_ops_application(
        resources=lambda ctx: build_ops_resources(
            provider,
            user_from_request(ctx.request),
            directory / "memory",
        ),
        tracer=tracer,
        workspace_id="ops",
    )
    ops_chat = open_ops_assistant(
        ops_app,
        store=SessionStore(FileKVBackend(str(directory / "sessions" / "ops"))),
    )

    admin_user = os.getenv("TRACE_USER")
    admin_password = os.getenv("TRACE_PASSWORD")
    admin = (
        AdminRoutes(
            prefix="/admin",
            username=admin_user,
            password=admin_password,
        )
        if admin_user and admin_password
        else None
    )

    app = cast(
        FastAPI,
        create_workspace_app(
            [
                Workspace(
                    "/research",
                    research_app,
                    chat=research_chat,
                    workspace_id="research",
                    request_factory=_request_user,
                ),
                Workspace(
                    "/ops",
                    ops_app,
                    chat=ops_chat,
                    workspace_id="ops",
                    request_factory=_request_user,
                ),
            ],
            traces=traces,
            admin=admin,
            title="reactifact workspaces",
            description="Two LLM domains with shared traces, scoped dashboards.",
        ),
    )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index() -> str:
        return _index_page(admin is not None)

    @app.get("/research", include_in_schema=False)
    @app.get("/ops", include_in_schema=False)
    async def workspace_redirect(request: Request) -> RedirectResponse:
        return RedirectResponse(request.url.path + "/")

    @app.get("/research/", response_class=HTMLResponse, include_in_schema=False)
    async def research_page() -> str:
        return _chat_page("research")

    @app.get("/ops/", response_class=HTMLResponse, include_in_schema=False)
    async def ops_page() -> str:
        return _chat_page("ops")

    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "examples.workspaces.web:create_app",
        factory=True,
        host="127.0.0.1",
        port=8000,
    )
