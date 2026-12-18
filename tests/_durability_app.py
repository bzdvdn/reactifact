"""Models and native Flow units used by the cross-process durability tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Flow, PendingAction


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Echoed(BaseModel):
    text: str


class Doc(BaseModel):
    text: str


async def answer_question(question: Artifact[Question]) -> Artifact[Answer]:
    return Artifact(Answer(text=question.data.text.upper()), id=f"answer:{question.id}")


async def echo_answer(answer: Artifact[Answer]) -> Artifact[Echoed]:
    return Artifact(Echoed(text=answer.data.text + "!"), id=f"echo:{answer.id}")


async def notify_doc(doc: Artifact[Doc]) -> PendingAction:
    return PendingAction(
        kind="notify",
        idempotency_key=f"order:{doc.data.text}",
        payload={"to": "ops@example.com"},
    )


async def notify_many(doc: Artifact[Doc]) -> list[PendingAction]:
    return [
        PendingAction(
            kind="notify",
            idempotency_key=f"order:{name}",
            payload={"to": "ops@example.com", "doc": doc.data.text},
        )
        for name in ("a", "b", "c")
    ]


def flow_group(name: str, fn: Callable[..., Any]) -> Any:
    flow = Flow(name)
    node = flow.node(fn, name=name)
    flow.output(node)
    return flow.compile(validate=False).groups[0]


ANSWER_GROUP = flow_group("answerer", answer_question)
ECHO_GROUP = flow_group("echoer", echo_answer)
NOTIFY_GROUP = flow_group("notifier", notify_doc)
MULTI_NOTIFY_GROUP = flow_group("multi-notifier", notify_many)
