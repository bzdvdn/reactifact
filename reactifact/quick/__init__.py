"""reactifact.quick — legacy compatibility facade (not the recommended on-ramp).

New code should use `reactifact.recipes.llm_step`, the other recipes and
explicit `Pipeline`/`Application` wiring. This module remains importable so
existing callers keep working; every object is built from the same primitives
(`Context`/`Artifact`/`Effects`/`Patch`/`Step`/`Consume`) and exposes the real
`Group` and `Context`, so migration does not require a rewrite (see
`docs/en/quickstart.md` for the current `llm_step` recipe).

Four entry points cover the recurring first tasks:

    from reactifact.quick import agent, rag, tools_agent, chat_agent

    # 1) one structured LLM call
    qa = agent(system="Answer in one sentence.", schema=AnswerBody)
    body = await qa.ask("What are the three states of water?")

    # 2) retrieval over your own files, with provenance
    r = rag({"docs": "./docs", "costs": "./costs.csv"})
    answer = await r.ask("what's the total gpu cost?")   # answer.text, answer.sources

    # 3) an LLM with tools
    t = tools_agent(system="You are ops.", tools=[check_status])
    text = await t.ask("is checkout-api healthy?")

    # 4) a session-persisted chat facade
    c = chat_agent(pipeline, llm=provider)

Every entry point takes `llm=<LLMProvider>` (default `from_env()`).

Nothing here hides the artifact model: `agent(...)` produces artifacts with
provenance like any other step; `rag(...)` links every answer `supported_by`
the documents it used. The facade only removes the boilerplate of assembling
those steps for the common case. For anything beyond it, write steps by
hand — see `docs/en/patterns.md`.

Layout: each entry point is its own module (`agent`, `rag`, `tools_agent`,
`chat`), with the shared artifact models in `models` and the cross-cutting
helpers in `_shared` — all re-exported here, so the public import surface is
just `reactifact.quick`.
"""

from __future__ import annotations

from .agent import QuickAgent, agent
from .chat import chat_agent
from .models import Answer, Doc, Question
from .rag import RAG_ANSWER_SYSTEM, AnswerBuilder, DocBuilder, QuickRAG, rag
from .tools_agent import QuickToolsAgent, tools_agent

__all__ = [
    "Answer",
    "AnswerBuilder",
    "Doc",
    "DocBuilder",
    "Question",
    "QuickAgent",
    "QuickRAG",
    "QuickToolsAgent",
    "RAG_ANSWER_SYSTEM",
    "agent",
    "chat_agent",
    "rag",
    "tools_agent",
]
