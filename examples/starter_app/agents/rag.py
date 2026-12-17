"""`rag` mode: search → materialize → answer as explicit reactive agents."""

from __future__ import annotations

from typing import Any

from reactifact import Artifact, Context, Effects, Group, Pipeline, Step
from reactifact.consume import Consume
from reactifact.recipes import fan_out_sources, find_all, materialize_doc
from reactifact.sources import SourceRef
from reactifact.structured import llm_reply as structured_reply

from ..models import Doc, Question, RagAnswer

RAG_SYSTEM = (
    "Answer the question using only the provided sources. Cite sources by "
    "their locator when you use them. If the sources do not contain the "
    "answer, say so plainly — do not invent facts."
)


class _SearchStep(Step):
    def __init__(self) -> None:
        super().__init__(produces=SourceRef, select=[Question])

    async def run(
        self,
        context: Context,
        effects: Effects,
        trigger: Artifact[Any] | None,
        inputs: list[Artifact[Any]],
    ) -> None:
        question = (
            trigger
            if isinstance(trigger, Artifact) and isinstance(trigger.data, Question)
            else None
        )
        if question is None:
            question = next(
                (item for item in inputs if isinstance(item.data, Question)), None
            )
        if question is None:
            return None
        await fan_out_sources(
            context,
            question.data.text,
            owner_id=question.id,
            limit=5,
        )
        return None


class _ResolveStep(Step):
    def __init__(self) -> None:
        super().__init__(produces=Doc, select=[SourceRef])

    async def run(
        self,
        context: Context,
        effects: Effects,
        trigger: Artifact[Any] | None,
        inputs: list[Artifact[Any]],
    ) -> None:
        ref = (
            trigger
            if isinstance(trigger, Artifact) and isinstance(trigger.data, SourceRef)
            else None
        )
        if ref is None:
            return None
        await materialize_doc(context, ref, doc_type=Doc)
        return None


class _AnswerStep(Step):
    def __init__(self) -> None:
        super().__init__(
            produces=RagAnswer,
            select=[Consume(Doc), Consume(Question, wakes=False)],
        )

    async def run(
        self,
        context: Context,
        effects: Effects,
        trigger: Artifact[Any] | None,
        inputs: list[Artifact[Any]],
    ) -> None:
        question = context.latest(Question)
        docs = find_all(inputs, Doc)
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
        handle = effects.create_once_from(
            question,
            RagAnswer(
                text=text,
                sources=[doc.data.locator for doc in docs if doc.data.locator],
            ),
        )
        if handle is None:
            return None
        for doc in docs:
            handle.link("supported_by", doc)
        return None


RAG_PIPELINE = Pipeline(seed_type=Question, answer_type=RagAnswer, name="starter-rag")
RAG_PIPELINE.mount(
    [
        Group(steps=[_SearchStep()], on=[Question], name="search"),
        Group(steps=[_ResolveStep()], on=[SourceRef], name="resolve"),
        Group(
            steps=[_AnswerStep()],
            on=[Consume(Doc), Consume(Question, wakes=False)],
            name="answer",
        ),
    ]
)

__all__ = ["RAG_PIPELINE", "RAG_SYSTEM"]
