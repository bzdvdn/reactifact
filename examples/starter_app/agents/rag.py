"""`rag` mode: typed search → materialize → answer over explicit Flow ports."""

from __future__ import annotations

from reactifact import SUPPORTED_BY, Artifact, Context, Flow, Linked
from reactifact.recipes import search_sources, source_ref_id
from reactifact.sources import SourceRef
from reactifact.structured import llm_reply as structured_reply

from ..models import Doc, Question, RagAnswer

RAG_SYSTEM = (
    "Answer the question using only the provided sources. Cite sources by "
    "their locator when you use them. If the sources do not contain the "
    "answer, say so plainly — do not invent facts."
)


async def search_docs(
    context: Context,
    question: Artifact[Question],
) -> list[Artifact[SourceRef]]:
    refs = await search_sources(
        context,
        question.data.text,
        owner_id=question.id,
        limit=5,
    )
    return [Artifact(ref, id=source_ref_id(ref, question.id)) for ref in refs]


async def resolve_doc(
    context: Context,
    ref: Artifact[SourceRef],
) -> Linked[Artifact[Doc]] | None:
    source = context.resources.get_source(ref.data.source_id)
    if source is None:
        return None
    try:
        content = await source.resolve(ref.data)
    except Exception:  # noqa: BLE001 — an unreadable source is omitted
        return None
    return Linked(
        Artifact(
            Doc(
                text=str(content),
                locator=ref.data.locator,
                title=ref.data.title,
            ),
            id=f"resolved:{ref.id}",
        ),
        links=[("materialized_from", ref)],
    )


async def answer_question(
    context: Context,
    question: Artifact[Question] | None,
    docs: list[Artifact[Doc]],
) -> Linked[RagAnswer] | None:
    if question is None or not docs:
        return None
    prompt = "\n\n".join(f"[{doc.data.locator}]\n{doc.data.text}" for doc in docs)
    text = await structured_reply(
        context.resources.llm,
        system=RAG_SYSTEM,
        user=f"Question: {question.data.text}\n\nSources:\n{prompt}",
    )
    if not text:
        return None
    return Linked(
        RagAnswer(
            text=text,
            sources=[doc.data.locator for doc in docs if doc.data.locator],
        ),
        links=tuple((SUPPORTED_BY, doc) for doc in docs),
    )


flow = Flow(name="starter-rag")
_question = flow.input(Question)
_search = flow.node(search_docs, inputs={"question": _question}, name="search")
_docs = flow.node(resolve_doc, inputs={"ref": _search}, name="resolve")
_answer = flow.node(
    answer_question,
    inputs={
        "question": _question.readonly(),
        "docs": _docs.created.changed.debounce(),
    },
    name="answer",
)
flow.output(_answer)

#: The starter RAG flow (compatibility name used by the app).
RAG_FLOW = flow

__all__ = [
    "RAG_FLOW",
    "RAG_SYSTEM",
    "answer_question",
    "flow",
    "resolve_doc",
    "search_docs",
]
