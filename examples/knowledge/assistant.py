"""knowledge assistant assembly — definition → `Application` → `Chat`.

The text corpus is indexed through `reactifact.knowledge` (see `index.py`); the
app wiring the console (`chat.py`) and the web transport (`web.py`) share lives
here: resources, the terminal reply, and the transcript shape.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from examples.knowledge.agents import PIPELINE
from examples.knowledge.index import KnowledgeBackend, build_backend
from examples.knowledge.models import (
    Answer,
    Calculation,
    ChatReply,
    Claim,
    ResearchTurn,
    UserQuery,
)
from reactifact import (
    Application,
    Budget,
    Chat,
    RunConfig,
    RuntimeResources,
    SessionStore,
)
from reactifact.chat import ChatMemory
from reactifact.providers import openai_llm, openrouter_llm
from reactifact.recipes import load_skills
from reactifact.recipes.conversation import MessageSpec, Transcript
from reactifact.sources import CSVSource
from reactifact.tracing import Tracer, TraceStore

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

KNOWLEDGE_DOCS = ROOT / "docs"
KNOWLEDGE_SKILLS = ROOT / "skills"

FALLBACK_REPLY = "Failed to assemble an answer. Try rephrasing the question."

#: Sentinel: resolve the LLM from the environment (the demo default).
_UNSET = object()


def build_llm() -> Any:
    """Explicit provider for this demo: OpenRouter (default) or a local
    OpenAI-compatible endpoint; `None` when no key is configured → the demo
    runs offline on deterministic fallbacks."""
    import os

    if os.getenv("OPENROUTER_API_KEY"):
        return openrouter_llm(max_tokens=2048)
    if os.getenv("OPENAI_BASE_URL"):
        return openai_llm(
            base_url=os.getenv("OPENAI_BASE_URL", ""),
            api_key=os.getenv("OPENAI_API_KEY", ""),
            model=os.getenv("OPENAI_MODEL", ""),
            max_tokens=2048,
        )
    return None


def build_resources(
    llm: Any = _UNSET,
    *,
    backend: KnowledgeBackend | None = None,
) -> RuntimeResources:
    """The demo's sources (+ optional LLM). `llm`: from env by default;
    pass an explicit provider or `None` for hermetic tests/fallbacks.

    Text docs are indexed and queried through `reactifact.knowledge`; the CSV
    cost table stays a structured `CSVSource` so arithmetic remains
    deterministic (§29, §67).
    """
    if llm is _UNSET:
        llm = build_llm()
    backend = backend or build_backend()
    resources = RuntimeResources(
        llm=llm,
        sources={
            "knowledge": backend.source,
            "costs": CSVSource(str(KNOWLEDGE_DOCS / "costs"), source_id="costs"),
        },
    )
    resources.set("knowledge_backend", backend)
    # Skills (§67, reactifact.recipes.skills): parsed once, matched per-turn in
    # BuildAnswer against the situation, not the raw question.
    resources.set("skills", _skills())
    return resources


@lru_cache(maxsize=1)
def _skills() -> list[Any]:
    return load_skills(KNOWLEDGE_SKILLS)


def terminal_reply(ctx: Any, msg_id: str) -> dict[str, Any]:
    """Terminal reply for a message: Answer → ChatReply → insufficient."""
    answers = [a for a in ctx.list_artifacts(Answer) if a.data.query_id == msg_id]
    if answers:
        answer = max(answers, key=lambda a: a.created_at).data
        claims = [
            {
                "text": c.data.text,
                "confidence": c.data.confidence,
                "status": "conflict" if c.data.conflict else c.data.status,
            }
            for c in ctx.list_artifacts(Claim)
            if c.data.query_id == msg_id
        ]
        calculations = [
            {
                "description": c.data.description,
                "value": c.data.value,
                "column": c.data.column,
            }
            for c in ctx.list_artifacts(Calculation)
            if c.data.query_id == msg_id
        ]
        return {
            "reply": answer.text,
            "waiting": False,
            "sources": answer.sources,
            "claims": claims,
            "calculations": calculations,
        }
    replies = [r for r in ctx.list_artifacts(ChatReply) if r.data.query_id == msg_id]
    if replies:
        latest = max(replies, key=lambda r: r.created_at)
        return {"reply": latest.data.text, "waiting": False, "sources": []}
    turns = [t for t in ctx.list_artifacts(ResearchTurn) if t.data.query_id == msg_id]
    if turns and turns[0].data.status == "insufficient":
        return {
            "reply": "Nothing found in the documentation. Rephrase your question.",
            "waiting": False,
            "sources": [],
            "insufficient": True,
        }
    return {"reply": FALLBACK_REPLY, "waiting": False, "sources": []}


def _answer_text(answer: Any) -> str:
    """Assistant render: the answer prose plus a trailing Sources block."""
    text: str = answer.text
    if answer.sources:
        text += "\n\nSources:\n" + "\n".join(f"• {s}" for s in answer.sources)
    return text


#: The thread is three artifact types; `Transcript` merges them by role and
#: renders the `Answer` side (prose + sources) via `MessageSpec.render`.
_TRANSCRIPT = Transcript(
    [
        MessageSpec(UserQuery, "user"),
        MessageSpec(ChatReply, "assistant"),
        MessageSpec(Answer, "assistant", render=_answer_text),
    ]
)


def session_state(ctx: Any) -> dict[str, Any]:
    return _TRANSCRIPT.state(ctx)


def build_assistant(
    *,
    store: SessionStore,
    llm: Any = _UNSET,
    backend: KnowledgeBackend | None = None,
    trace_store: TraceStore | None = None,
) -> Chat:
    """Compile `PIPELINE` and open its `Chat` with the knowledge hooks."""
    app = Application(
        PIPELINE,
        config=RunConfig(
            resources=lambda _ctx: build_resources(llm=llm, backend=backend),
            budget=Budget(max_runs=200),
            max_concurrency=4,
            tracer=(lambda: Tracer(store=trace_store)) if trace_store else None,
        ),
    )
    return app.chat(
        store=store,
        reply=terminal_reply,
        session_state=session_state,
        # Bound a long-lived session's commit history (artifacts untouched).
        memory=ChatMemory(compact_commits=500),
    )
