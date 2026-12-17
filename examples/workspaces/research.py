"""Research workspace: a small LLM chat over a docs-style system prompt.

This is deliberately the simple half of the example: one typed step, one
`Chat`, one trace scope. The ops workspace (reused from `examples/devops`)
shows tools, HITL and a larger pipeline under the same shared trace store.
"""

from __future__ import annotations

from reactifact import (
    Application,
    Artifact,
    Chat,
    Flow,
    LLMProvider,
    RunConfig,
    RuntimeResources,
    SessionStore,
)
from reactifact.chat import ChatMemory
from reactifact.structured import llm_reply
from reactifact.tracing import Tracer

from .models import ResearchQuestion, ResearchReply

OFFLINE_REPLY = (
    "No model is configured. Set OPENROUTER_API_KEY, or OPENAI_BASE_URL + "
    "OPENAI_API_KEY, in examples/workspaces/.env."
)

RESEARCH_SYSTEM = (
    "You are the research workspace of a multi-domain assistant. Answer in a "
    "few short paragraphs. Cite the document title when the user refers to one; "
    "if you do not know, say so instead of inventing a source."
)


async def research_answer(
    question: Artifact[ResearchQuestion],
    llm: LLMProvider | None,
) -> ResearchReply:
    text = await llm_reply(llm, system=RESEARCH_SYSTEM, user=question.data.text)
    return ResearchReply(text=text or OFFLINE_REPLY)


RESEARCH_FLOW = Flow(name="research")
_question = RESEARCH_FLOW.input(ResearchQuestion)
_answer = RESEARCH_FLOW.node(
    research_answer,
    inputs={"question": _question},
    name="research_answer",
)
RESEARCH_FLOW.output(_answer)


def build_research_application(
    *,
    llm: LLMProvider | None,
    tracer: Tracer,
    workspace_id: str = "research",
) -> Application:
    return RESEARCH_FLOW.compile(
        config=RunConfig(
            resources=RuntimeResources(llm=llm),
            tracer=tracer,
            workspace_id=workspace_id,
        ),
    )


def open_research_assistant(app: Application, *, store: SessionStore) -> Chat:
    return app.chat(
        store=store,
        memory=ChatMemory(compact_commits=500),
    )


def build_research_assistant(
    *,
    store: SessionStore,
    llm: LLMProvider | None,
    tracer: Tracer,
    workspace_id: str = "research",
) -> Chat:
    """Build the research `Application` and open its sessionful `Chat`."""
    app = build_research_application(llm=llm, tracer=tracer, workspace_id=workspace_id)
    return open_research_assistant(app, store=store)


__all__ = [
    "OFFLINE_REPLY",
    "RESEARCH_FLOW",
    "RESEARCH_SYSTEM",
    "build_research_application",
    "build_research_assistant",
    "open_research_assistant",
    "research_answer",
]
