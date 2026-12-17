"""Models and small groups used by the cross-process durability tests."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Consume, PendingAction
from reactifact._group import Group
from reactifact._step import Ensure, step
from reactifact.interaction import Act


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Echoed(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


@step(produces=Answer)
async def answer_question(question: Artifact[Question]) -> Ensure[Answer]:
    return Ensure(Answer(text=question.data.text.upper()), id=f"answer:{question.id}")


@step(produces=Echoed)
async def echo_answer(answer: Artifact[Answer]) -> Ensure[Echoed]:
    return Ensure(Echoed(text=answer.data.text + "!"), id=f"echo:{answer.id}")


@step(produces=PendingAction)
async def notify_doc(doc: Artifact[Doc]) -> None:
    Act(
        "notify",
        key=f"order:{doc.data.text}",
        payload={"to": "ops@example.com"},
    ).apply()


@step(produces=PendingAction)
async def notify_many(doc: Artifact[Doc]) -> None:
    for name in ("a", "b", "c"):
        Act(
            "notify",
            key=f"order:{name}",
            payload={"to": "ops@example.com", "doc": doc.data.text},
        ).apply()


ANSWER_GROUP = Group(
    Group("answerer", steps=[answer_question]),
    on=[Consume(Question)],
)
ECHO_GROUP = Group(
    Group("echoer", steps=[echo_answer]),
    on=[Consume(Answer)],
)
NOTIFY_GROUP = Group(
    Group("notifier", steps=[notify_doc]),
    on=[Consume(Doc)],
)
MULTI_NOTIFY_GROUP = Group(
    Group("multi-notifier", steps=[notify_many]),
    on=[Consume(Doc)],
)
