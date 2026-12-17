import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import Artifact, Consume, Context, Effects
from reactifact._group import Group
from reactifact._step import Latest, Scope, Step
from reactifact.runtime import Runtime


class Question(BaseModel):
    query_id: str
    text: str


class Doc(BaseModel):
    query_id: str
    text: str


class Answer(BaseModel):
    query_id: str
    text: str


class Compose(Step):
    select = (Question, Doc)
    produces = (Answer,)
    scope = "query_id"

    async def run(self, question: Question, docs: list[Doc], effects: Effects) -> None:
        effects.upsert(
            Answer(query_id=question.query_id, text="+".join(d.text for d in docs)),
            id=f"answer:{question.query_id}",
        )


class ComposeAgent(Group):
    steps = [Compose()]


def test_typed_inputs_are_scoped_to_the_trigger_query_id():
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))
    context.create(Doc(query_id="q1", text="c"))

    asyncio.run(Runtime(context, groups=[ComposeAgent()]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers["q1"] == "a+c"
    assert answers["q2"] == "b"


class Related(Step):
    select = (Question,)
    produces = (Answer,)
    scope = "query_id"

    async def run(self, question: Question, effects: Effects) -> None:
        docs = self.related_all(Doc)
        effects.upsert(
            Answer(
                query_id=question.query_id, text="+".join(d.data.text for d in docs)
            ),
            id=f"answer:{question.query_id}",
        )


class RelatedAgent(Group):
    steps = [Related()]


def test_related_returns_only_same_scope_artifacts():
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))
    context.create(Doc(query_id="q1", text="c"))

    asyncio.run(Runtime(context, groups=[RelatedAgent()]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers["q1"] == "a+c"
    assert answers["q2"] == "b"


class Extract(Step):
    select = (Question,)
    produces = (Answer,)
    scope = "query_id"

    async def run(
        self,
        call,
        question: Question,
        latest: Annotated[Doc, Latest()],
    ) -> Answer:
        assert call.scope == question.query_id
        return Answer(
            query_id=question.query_id,
            text=f"{question.text}:{latest.text if latest else 'none'}",
        )


def test_latest_and_call_scope_are_correlated_to_the_trigger():
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))
    context.create(Doc(query_id="q1", text="c"))

    asyncio.run(
        Runtime(context, groups=[Group(name="extract", steps=[Extract()])]).arun()
    )

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers["q1"] == "one:c"
    assert answers["q2"] == "two:b"


class CursorStep(Step):
    select = (Question,)
    produces = (Answer,)

    async def run(self, call, question: Question) -> None:
        assert call.trigger is not None
        vector = call.cursor.get(Question, {})
        call.effects.upsert(
            Answer(
                query_id=question.query_id,
                text=str(vector.get(call.trigger.id, -1)),
            ),
            id="cursor-answer",
        )


def test_call_cursor_exposes_input_versions():
    context = Context()
    question = context.create(Question(query_id="q1", text="one"))
    runtime = Runtime(context, groups=[Group(name="cursor", steps=[CursorStep()])])

    asyncio.run(runtime.arun())
    assert context.get("cursor-answer").data.text == "0"

    context.update(question.id, Question(query_id="q1", text="two"))
    asyncio.run(runtime.arun())
    assert context.get("cursor-answer").data.text == "1"


class CollectDocs(Step):
    select = (Question, Doc)
    produces = (Answer,)
    scope = "query_id"

    async def run(
        self,
        question: Question,
        docs: list[Artifact[Doc]],
        effects: Effects,
    ) -> None:
        assert all(isinstance(doc, Artifact) for doc in docs)
        effects.upsert(
            Answer(
                query_id=question.query_id,
                text="+".join(doc.data.text for doc in docs),
            ),
            id=f"collect:{question.query_id}",
        )


class CollectAgent(Group):
    steps = [CollectDocs()]


def test_typed_artifact_lists_are_scoped_to_the_trigger():
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(Question(query_id="q2", text="two"))
    context.create(Doc(query_id="q1", text="a"))
    context.create(Doc(query_id="q2", text="b"))
    context.create(Doc(query_id="q1", text="c"))

    asyncio.run(Runtime(context, groups=[CollectAgent()]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers["q1"] == "a+c"
    assert answers["q2"] == "b"


class Hypothesis(BaseModel):
    question_id: str
    text: str


class OwnerScoped(Step):
    select = (Hypothesis, Consume(Question, wakes=False))
    produces = (Answer,)
    scope = Scope("question_id", owner=Question)

    async def run(
        self,
        question: Artifact[Question],
        hypothesis: Hypothesis,
        effects: Effects,
    ) -> None:
        effects.upsert(
            Answer(
                query_id=question.id, text=f"{question.data.text}:{hypothesis.text}"
            ),
            id=f"owner:{question.id}",
        )


class OwnerScopedAgent(Group):
    steps = [OwnerScoped()]


def test_scope_owner_matches_owner_artifact_by_id():
    context = Context()
    q1 = context.create(Question(query_id="q1", text="one"))
    q2 = context.create(Question(query_id="q2", text="two"))
    context.create(Hypothesis(question_id=q1.id, text="h1"))
    context.create(Hypothesis(question_id=q2.id, text="h2"))

    asyncio.run(Runtime(context, groups=[OwnerScopedAgent()]).arun())

    answers = {a.data.query_id: a.data.text for a in context.list_artifacts(Answer)}
    assert answers[q1.id] == "one:h1"
    assert answers[q2.id] == "two:h2"


class LegacyDoc(BaseModel):
    turn_id: str
    text: str


class AliasScoped(Step):
    select = (Question, LegacyDoc)
    produces = (Answer,)
    scope = Scope("query_id", aliases=("turn_id",))

    async def run(
        self, question: Question, docs: list[LegacyDoc], effects: Effects
    ) -> None:
        effects.upsert(
            Answer(query_id=question.query_id, text="+".join(d.text for d in docs)),
            id=f"alias:{question.query_id}",
        )


def test_scope_alias_matches_a_renamed_correlation_field():
    context = Context()
    context.create(Question(query_id="q1", text="one"))
    context.create(LegacyDoc(turn_id="q1", text="kept"))

    with pytest.warns(UserWarning, match="using alias 'turn_id'"):
        asyncio.run(Runtime(context, steps=[AliasScoped()]).arun())

    answer = context.latest(Answer)
    assert answer is not None
    assert answer.data.text == "kept"
