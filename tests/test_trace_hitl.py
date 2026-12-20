"""HITL question ledger, API and inbox page."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from reactifact import Context, Flow, Human
from reactifact.config import RunConfig
from reactifact.tracing import AgentSpan, ArtifactRef, RunTrace, Tracer, TraceStore


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _ref(
    artifact_id: str,
    data_type: str,
    data: dict[str, Any],
    *,
    version: int = 0,
    op_type: str = "create",
) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        version=version,
        op_type=op_type,
        data_type=data_type,
        data=json.dumps(data),
    )


def _seed(store: TraceStore, trace: RunTrace) -> None:
    _run(store.export(trace))


class _ScopeRequest(BaseModel):
    key: str


class _ScopeApproval(BaseModel):
    approved: bool


class _ScopeReply(BaseModel):
    text: str


QUESTION = {
    "question": "Which namespace?",
    "kind": "clarify",
    "notes": {"query_id": "p1", "priority": "high"},
    "resolution_schema": {"type": "object", "properties": {"text": {"type": "string"}}},
    "answered": False,
    "resolution": None,
    "resolution_data": None,
    "resolved_at": None,
}


def test_hitl_ledger_tracks_ask_answer_wait_and_amendments(tmp_path):
    store = TraceStore(str(tmp_path / "hitl.db"))
    start = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    ask = RunTrace(
        id="ask",
        session_id="s1",
        scope="ws",
        outcome="completed",
        started_at=start,
        metadata={"user": "alice", "channel": "web"},
        asked_question_ids=["q1"],
        spans=[
            AgentSpan(
                agent="k8s",
                writes=[_ref("q1", "PendingQuestion", QUESTION)],
            )
        ],
    )
    _seed(store, ask)

    waiting = _run(store.hitl_questions(scope="ws"))
    assert waiting["total"] == 1
    assert waiting["stats"]["waiting"] == 1
    item = waiting["items"][0]
    assert item["id"] == "q1"
    assert item["question"] == "Which namespace?"
    assert item["kind"] == "clarify"
    assert item["status"] == "waiting"
    assert item["asked_in_run_id"] == "ask"
    assert item["asked_agent"] == "k8s"
    assert item["requested_by"] == "alice"
    assert item["requested_channel"] == "web"
    assert item["answered"] is False
    assert item["notes"] == {"query_id": "p1", "priority": "high"}
    assert isinstance(item["resolution_schema"], dict)
    assert item["wait_ms"] is not None

    resolved_at = start + timedelta(seconds=90)
    answered_question = {
        **QUESTION,
        "answered": True,
        "resolution": '{"text": "production"}',
        "resolution_data": {"text": "production"},
        "resolved_at": resolved_at.isoformat(),
    }
    answer = RunTrace(
        id="answer",
        session_id="s1",
        scope="ws",
        outcome="completed",
        started_at=start + timedelta(seconds=100),
        metadata={"answered_by": "bob", "channel": "telegram"},
        resumed_question_id="q1",
        resumed_question_ids=["q1"],
        spans=[
            AgentSpan(
                agent="k8s:human",
                reads=[
                    _ref(
                        "q1",
                        "PendingQuestion",
                        answered_question,
                        version=1,
                        op_type="read",
                    )
                ],
                writes=[_ref("human:q1", "Answer", {"text": "production"})],
            )
        ],
    )
    _seed(store, answer)
    answered = _run(store.hitl_questions(scope="ws"))["items"][0]
    assert answered["status"] == "answered"
    assert answered["answered"] is True
    assert answered["answered_in_run_id"] == "answer"
    assert answered["answered_in_run_ids"] == ["answer"]
    assert answered["resolution"] == '{"text": "production"}'
    assert answered["resolution_data"] == {"text": "production"}
    assert answered["answer_artifact_id"] == "human:q1"
    assert answered["answered_by"] == "bob"
    assert answered["resolved_at"] == resolved_at.isoformat()
    assert answered["wait_ms"] == 90000.0

    # A later run reading the old answered question must not steal/duplicate it.
    later = RunTrace(
        id="later",
        session_id="s1",
        scope="ws",
        outcome="completed",
        started_at=start + timedelta(seconds=200),
        spans=[
            AgentSpan(
                agent="history",
                reads=[
                    _ref(
                        "q1",
                        "PendingQuestion",
                        answered_question,
                        version=1,
                        op_type="read",
                    )
                ],
            )
        ],
    )
    _seed(store, later)
    still = _run(store.hitl_questions(scope="ws"))["items"][0]
    assert still["answered_in_run_id"] == "answer"
    assert still["answered_in_run_ids"] == ["answer"]

    # Re-answering/amending keeps a full list of answer runs.
    amended = RunTrace(
        id="amended",
        session_id="s1",
        scope="ws",
        outcome="completed",
        started_at=start + timedelta(seconds=300),
        resumed_question_ids=["q1"],
        spans=[],
    )
    _seed(store, amended)
    updated = _run(store.hitl_questions(scope="ws"))["items"][0]
    assert updated["answered_in_run_ids"] == ["answer", "amended"]
    assert updated["answered_in_run_id"] == "answer"


def test_hitl_ledger_legacy_spans_and_filters_expired(tmp_path):
    store = TraceStore(str(tmp_path / "legacy.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    legacy_q = {
        "question": "Approve deploy?",
        "kind": "approval",
        "answered": False,
        "resolution": None,
        "resolution_data": None,
        "notes": {"expires_at": "2020-01-01T00:00:00Z"},
    }
    _seed(
        store,
        RunTrace(
            id="legacy-ask",
            session_id="s2",
            outcome="completed",
            started_at=start,
            spans=[
                AgentSpan(
                    agent="deployer",
                    writes=[_ref("pendingquestion:old", "PendingQuestion", legacy_q)],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="legacy-answer",
            session_id="s2",
            outcome="completed",
            started_at=start + timedelta(seconds=5),
            spans=[
                AgentSpan(
                    agent="bridge",
                    reads=[
                        _ref(
                            "pendingquestion:old",
                            "PendingQuestion",
                            {
                                **legacy_q,
                                "answered": True,
                                "resolution": "yes",
                                "resolution_data": {"approved": True},
                                "resolved_at": (
                                    start + timedelta(seconds=4)
                                ).isoformat(),
                            },
                            version=1,
                            op_type="read",
                        )
                    ],
                )
            ],
        ),
    )
    rows = _run(store.hitl_questions())["items"]
    row = next(item for item in rows if item["id"] == "pendingquestion:old")
    assert row["answered_in_run_id"] == "legacy-answer"
    assert row["resolution"] == "yes"
    assert row["asked_in_run_id"] == "legacy-ask"
    assert row["kind"] == "approval"

    # A new waiting question with an already-past deadline is reported expired.
    _seed(
        store,
        RunTrace(
            id="ask-expired",
            session_id="s3",
            outcome="completed",
            started_at=start,
            asked_question_ids=["q-expired"],
            spans=[
                AgentSpan(
                    agent="a",
                    writes=[
                        _ref(
                            "q-expired",
                            "PendingQuestion",
                            {
                                "question": "Late?",
                                "kind": "clarify",
                                "answered": False,
                                "resolution": None,
                                "resolution_data": None,
                                "notes": {"expires_at": "2020-01-01T00:00:00Z"},
                            },
                        )
                    ],
                )
            ],
        ),
    )
    expired = _run(store.hitl_questions(status="expired"))
    assert [item["id"] for item in expired["items"]] == ["q-expired"]
    assert expired["items"][0]["status"] == "expired"

    waiting = _run(store.hitl_questions(status="waiting"))
    assert waiting["items"] == []
    answered = _run(store.hitl_questions(status="answered"))
    assert [item["id"] for item in answered["items"]] == ["pendingquestion:old"]
    assert [
        item["id"] for item in _run(store.hitl_questions(kind="approval"))["items"]
    ] == ["pendingquestion:old"]
    assert [item["id"] for item in _run(store.hitl_questions(q="deploy"))["items"]] == [
        "pendingquestion:old"
    ]
    assert _run(store.hitl_questions(session_id="s3"))["total"] == 1
    paged = _run(store.hitl_questions(sort="asked_at", order="asc", limit=1, offset=1))
    assert paged["total"] == 2
    assert len(paged["items"]) == 1

    store._delete_session_sync("s2")
    assert _run(store.hitl_questions(session_id="s2"))["total"] == 0


def test_hitl_api_and_inbox_page(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "api.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index, scope in enumerate(("ws1", "ws2")):
        _seed(
            store,
            RunTrace(
                id=f"ask-{index}",
                session_id=f"s{index}",
                scope=scope,
                outcome="completed",
                started_at=start + timedelta(seconds=index),
                asked_question_ids=[f"q{index}"],
                spans=[
                    AgentSpan(
                        agent="a",
                        writes=[
                            _ref(
                                f"q{index}",
                                "PendingQuestion",
                                {
                                    "question": f"Question {index}?",
                                    "kind": "clarify",
                                    "answered": False,
                                    "resolution": None,
                                    "resolution_data": None,
                                },
                            )
                        ],
                    )
                ],
            ),
        )
    _seed(
        store,
        RunTrace(
            id="ans-0",
            session_id="s0",
            scope="ws1",
            outcome="completed",
            started_at=start + timedelta(seconds=5),
            resumed_question_ids=["q0"],
            spans=[],
        ),
    )

    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    result = client.get("/api/hitl")
    assert result.status_code == 200
    data = result.json()
    assert data["total"] == 2
    assert data["stats"]["answered"] == 1
    assert data["stats"]["waiting"] == 1
    assert data["stats"]["sessions"] == 2
    assert {item["id"] for item in data["items"]} == {"q0", "q1"}
    assert [
        item["id"]
        for item in client.get("/api/hitl", params={"status": "answered"}).json()[
            "items"
        ]
    ] == ["q0"]
    assert [
        item["id"]
        for item in client.get("/api/hitl", params={"scope": "ws2"}).json()["items"]
    ] == ["q1"]
    assert [
        item["id"]
        for item in client.get("/api/hitl", params={"q": "Question 1"}).json()["items"]
    ] == ["q1"]
    assert client.get("/api/hitl", params={"status": "bad"}).status_code == 422

    page = client.get("/hitl")
    assert page.status_code == 200
    assert "/api/hitl" in page.text
    assert "HITL inbox" in page.text

    scoped = FastAPI()
    scoped.include_router(create_trace_router(store, scope="ws1"))
    scoped_client = TestClient(scoped)
    assert [item["id"] for item in scoped_client.get("/api/hitl").json()["items"]] == [
        "q0"
    ]


def test_hitl_bridge_spans_read_only_the_trigger_question() -> None:
    """Repeated HITL links must not copy every old question into each span."""

    async def ask(request: _ScopeRequest) -> Human[_ScopeApproval]:
        return Human(
            f"Approve {request.key}?",
            kind="approval",
            id=f"approval:{request.key}",
        )

    async def finish(approval: _ScopeApproval) -> _ScopeReply:
        return _ScopeReply(text=str(approval.approved).lower())

    flow = Flow("hitl-read-scope")
    request = flow.input(_ScopeRequest)
    asked = flow.node(ask, inputs={"request": request}, name="asker")
    reply = flow.node(
        finish,
        inputs={"approval": asked.case(_ScopeApproval)},
        name="finisher",
    )
    flow.output(reply)

    async def scenario() -> list[RunTrace]:
        store = TraceStore(":memory:")
        app = flow.compile(
            validate=False,
            config=RunConfig(tracer=Tracer(store=store)),
        )
        ctx = Context()
        runtime = app.runtime(ctx)
        for index, key in enumerate(("one", "two"), start=1):
            ctx.create(_ScopeRequest(key=key))
            await runtime.arun()
            question = ctx.latest_pending_question()
            assert question is not None
            ctx.resume(question.id, _ScopeApproval(approved=index % 2 == 1))
            await runtime.arun()
        listed = await store.query(limit=20)
        traces = [await store.get(item["id"]) for item in listed["items"]]
        return [trace for trace in traces if trace is not None]

    traces = _run(scenario())
    bridge_spans = [
        span for trace in traces for span in trace.spans if ":human:" in span.agent
    ]
    assert len(bridge_spans) == 2
    for span in bridge_spans:
        assert [ref.artifact_id for ref in span.reads] == [span.event_artifact_id]
        assert span.reads[0].data_type == "PendingQuestion"
