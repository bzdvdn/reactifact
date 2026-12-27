"""Typed HITL answers: validation, Chat.respond and the HTTP answer route."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import (
    AnswerValidationError,
    Artifact,
    Chat,
    Flow,
    Human,
    PendingQuestion,
    validate_answer,
)
from reactifact.chat import ChatConfigError
from reactifact.web import create_chat_router


class Question(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool
    comment: str = ""

    @property
    def label(self) -> str:
        return f"{self.approved}:{self.comment}"


class Result(BaseModel):
    status: str
    comment: str = ""


class FreeText(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


def _approval_flow() -> Flow:
    async def ask(question: Question) -> Human[Approval]:
        return Human(
            f"Approve {question.text}?",
            kind="approval",
            id="approval:ship",
        )

    async def deploy(approval: Approval) -> Result:
        if not approval.approved:
            return Result(status="cancelled", comment=approval.comment)
        return Result(status="deployed", comment=approval.comment)

    flow = Flow("approval")
    question = flow.input(Question)
    asked = flow.node(ask, inputs={"question": question}, name="ask")
    done = flow.node(
        deploy,
        inputs={"approval": asked.case(Approval)},
        name="deploy",
    )
    flow.output(done)
    return flow


def _free_text_flow() -> Flow:
    async def ask(question: Question) -> Human[FreeText]:
        return Human("Type a note")

    async def finish(note: FreeText) -> Result:
        return Result(status="done", comment=note.text)

    flow = Flow("free-text")
    question = flow.input(Question)
    asked = flow.node(ask, inputs={"question": question}, name="ask")
    done = flow.node(finish, inputs={"note": asked.case(FreeText)}, name="finish")
    flow.output(done)
    return flow


def test_validate_answer_free_text_and_typed_payloads() -> None:
    assert validate_answer(None, "yes") == "yes"
    assert validate_answer(None, {"a": 1}) == {"a": 1}
    assert validate_answer(Approval.model_json_schema(), {"approved": True}) == {
        "approved": True
    }
    assert validate_answer(
        Approval.model_json_schema(), Approval(approved=False, comment="no")
    ) == {"approved": False, "comment": "no"}

    with pytest.raises(AnswerValidationError) as missing:
        validate_answer(Approval.model_json_schema(), {"comment": "no"})
    assert any("approved" in message for message in missing.value.errors)

    with pytest.raises(AnswerValidationError) as wrong_type:
        validate_answer(Approval.model_json_schema(), {"approved": "yes"})
    assert any("boolean" in message for message in wrong_type.value.errors)

    with pytest.raises(AnswerValidationError, match="expected an object"):
        validate_answer(Approval.model_json_schema(), "yes")

    with pytest.raises(AnswerValidationError, match="expected a string or object"):
        validate_answer(None, 42)


def test_chat_respond_resumes_human_with_validation() -> None:
    async def scenario() -> None:
        chat = Chat(_approval_flow(), validate=True)
        first = await chat.invoke("ship it", session_id="s1")
        assert first["waiting"] is True
        question = first["question"]
        assert question["id"] == "approval:ship"
        assert question["schema"]["required"] == ["approved"]

        with pytest.raises(AnswerValidationError) as invalid:
            await chat.respond("s1", question["id"], {"approved": "yes"})
        assert any("boolean" in message for message in invalid.value.errors)

        session = await chat.session("s1")
        pending = session.context.pending_questions()
        assert len(pending) == 1
        assert pending[0].data.answered is False
        assert pending[0].data.resolution_data is None

        second = await chat.respond(
            "s1", question["id"], {"approved": True, "comment": "LGTM"}
        )
        assert second["waiting"] is False
        assert second["answer"] == {"status": "deployed", "comment": "LGTM"}

        session = await chat.session("s1")
        approvals = session.context.list_artifacts(Approval)
        assert [approval.data for approval in approvals] == [
            Approval(approved=True, comment="LGTM")
        ]
        pending = session.context.pending_questions()
        assert pending == []
        answered = session.context.get(question["id"])
        assert answered is not None
        assert isinstance(answered.data, PendingQuestion)
        assert answered.data.answered is True
        assert answered.data.resolution_data == {
            "approved": True,
            "comment": "LGTM",
        }

        with pytest.raises(ChatConfigError, match="already answered"):
            await chat.respond("s1", question["id"], {"approved": False})

        with pytest.raises(LookupError, match="no pending question"):
            await chat.respond("s1", "missing", {"approved": True})

    asyncio.run(scenario())


def test_chat_respond_free_text_question_without_schema() -> None:
    async def ask_or_answer(
        art: Artifact[Question | PendingQuestion],
    ) -> Reply | PendingQuestion | None:
        data = art.data
        if isinstance(data, PendingQuestion):
            if not data.answered:
                return None
            return Reply(text=data.answer_text())
        return PendingQuestion(question="Why?", kind="clarify")

    flow = Flow("free-answer")
    question = flow.input(Question)
    pending = flow.watch(PendingQuestion).changed.where(lambda p: bool(p.answered))
    node = flow.node(
        ask_or_answer,
        inputs={"art": flow.any_of(question, pending)},
        name="asker",
    )
    flow.output(node.case(Reply))

    async def scenario() -> None:
        chat = Chat(flow, validate=False)
        waiting = await chat.invoke("hi", "s")
        assert waiting["waiting"] is True
        assert waiting["question"]["schema"] is None
        resumed = await chat.respond("s", waiting["question"]["id"], "because")
        assert resumed["waiting"] is False
        assert resumed["answer"] == {"text": "because"}

    asyncio.run(scenario())


def test_chat_respond_stream_and_test_client() -> None:
    async def scenario() -> None:
        client = Chat(_free_text_flow(), validate=False).test_client()
        first = await client.invoke("hi", session_id="s")
        assert first["waiting"] is True
        qid = first["question"]["id"]

        events: list[Any] = []
        async for event in client.respond_stream("s", qid, {"text": "hello"}):
            events.append(event)
        assert events[-1].kind == "message"
        assert events[-1].payload["answer"] == {"status": "done", "comment": "hello"}

    asyncio.run(scenario())


def test_chat_answer_route_status_codes() -> None:
    flow = _approval_flow()
    chat = Chat(flow, validate=True)
    waiting = asyncio.run(chat.invoke("ship it", session_id="s1"))
    qid = waiting["question"]["id"]

    app = FastAPI()
    app.include_router(create_chat_router(chat))
    client = TestClient(app)

    invalid = client.post(
        "/api/chat/answer",
        json={"session_id": "s1", "question_id": qid, "answer": {"approved": 1}},
    )
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["errors"][0].startswith("approved")

    missing = client.post(
        "/api/chat/answer",
        json={"session_id": "s1", "question_id": "absent", "answer": {}},
    )
    assert missing.status_code == 404

    ok = client.post(
        "/api/chat/answer",
        json={
            "session_id": "s1",
            "question_id": qid,
            "answer": {"approved": True, "comment": "ok"},
        },
    )
    assert ok.status_code == 200
    assert ok.json()["waiting"] is False
    assert ok.json()["answer"] == {"status": "deployed", "comment": "ok"}

    again = client.post(
        "/api/chat/answer",
        json={"session_id": "s1", "question_id": qid, "answer": {"approved": False}},
    )
    assert again.status_code == 409

    # A router configured without the answer route stays read/compose only.
    without_answer = FastAPI()
    without_answer.include_router(
        create_chat_router(chat, routes_override={"answer": None})
    )
    assert (
        TestClient(without_answer)
        .post(
            "/api/chat/answer",
            json={"session_id": "s1", "question_id": qid, "answer": {}},
        )
        .status_code
        == 404
    )
