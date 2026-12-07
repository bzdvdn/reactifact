"""repair assistant assembly — definition → `Application` → `Chat`.

The pipeline (`agents`) owns the domain; this module owns the app wiring the
console (`chat.py`) and the web transport (`web.py`) share: resources, the
terminal reply, the transcript shape, and the HITL approval message.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from examples.repair.agents import PIPELINE
from examples.repair.models import ChatReply, Project, UserMsg
from examples.repair.services import Catalog, ImageRenderSettings
from reactifact import (
    Budget,
    Chat,
    Context,
    RunConfig,
    RuntimeResources,
    SessionStore,
)
from reactifact.chat import ChatMemory
from reactifact.providers import (
    embedder_from_env,
    image_from_env,
    openai_llm,
    openrouter_llm,
)
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.tracing import Tracer

load_dotenv()

ROOT = Path(__file__).resolve().parent

FALLBACK_REPLY = "Не удалось обработать запрос. Попробуйте ещё раз."


def build_llm() -> Any | None:
    """Explicit provider for this demo: OpenRouter (default) or a local
    OpenAI-compatible endpoint; `None` when no key is configured → offline."""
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


def build_resources(llm: Any) -> RuntimeResources:
    # Per-turn resources: Chat closes `owned=True` registrations after each
    # turn, so the image provider is rebuilt safely instead of leaking a client.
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


def terminal_reply(ctx: Context, msg_id: str) -> dict[str, Any]:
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


def session_state(ctx: Context) -> dict[str, Any]:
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


def build_assistant(
    *,
    store: SessionStore,
    llm: Any | None,
    tracer: Tracer | None = None,
) -> Chat:
    """Compile `PIPELINE` and open its `Chat` with the repair hooks."""
    app = PIPELINE.to_application(
        config=RunConfig(
            resources=lambda _ctx: build_resources(llm),
            budget=Budget(max_runs=200),
            max_concurrency=2,
            tracer=tracer,
        ),
        # A callable resources factory is opaque to static validation, so name
        # the injected service types here as well as on `chat(...)`.
        resource_types=[Catalog, ImageRenderSettings],
    )
    return app.chat(
        store=store,
        # Typed inputs supplied by the per-turn resources factory, not seeded
        # artifacts; they count as validation seeds.
        resource_types=[Catalog, ImageRenderSettings],
        reply=terminal_reply,
        session_state=session_state,
        # Bound a long-lived session's commit history (artifacts untouched, so
        # the UserMsg/ChatReply `query_id` correlation stays intact).
        memory=ChatMemory(compact_commits=500),
    )
