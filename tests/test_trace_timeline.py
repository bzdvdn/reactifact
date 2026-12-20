"""HITL run links, session timeline and session dashboard API."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    RelationRef,
    RunTrace,
    TraceStore,
)
from reactifact.tracing.timeline import build_session_timeline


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


def test_trace_store_persists_hitl_run_links_without_session_turn_numbers(tmp_path):
    store = TraceStore(str(tmp_path / "timeline.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="r1",
            session_id="s",
            outcome="completed",
            started_at=start,
            asked_question_ids=["q1"],
            metadata={"k": "v"},
        ),
    )
    _seed(
        store,
        RunTrace(
            id="r2",
            session_id="s",
            outcome="completed",
            started_at=start + timedelta(seconds=1),
            resumed_question_id="q1",
            resumed_question_ids=["q1"],
        ),
    )

    first = _run(store.get("r1"))
    second = _run(store.get("r2"))
    assert first is not None and first.asked_question_ids == ["q1"]
    assert first.resumed_question_ids == []
    assert second is not None and second.resumed_question_ids == ["q1"]
    assert second.resumed_question_id == "q1"
    assert second.asked_question_ids == []
    assert not hasattr(first, "turn_index")
    assert not hasattr(first, "previous_run_id")

    listed = _run(store.query(session_id="s", sort="started_at", order="asc"))
    items = listed["items"]
    assert [item["id"] for item in items] == ["r1", "r2"]
    assert items[0]["asked_question_ids"] == ["q1"]
    assert items[1]["resumed_question_ids"] == ["q1"]
    assert "turn_index" not in items[0]
    assert "previous_run_id" not in items[0]


def test_timeline_links_hitl_question_to_ask_and_answer_runs():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    question_v0 = {
        "question": "Which namespace?",
        "kind": "clarify",
        "notes": {"query_id": "p1"},
        "answered": False,
        "resolution": None,
        "resolution_data": None,
        "resolution_schema": {"type": "object"},
        "resolved_at": None,
    }
    question_v1 = {
        **question_v0,
        "answered": True,
        "resolution": '{"approved": false}',
        "resolution_data": {"approved": False},
        "resolved_at": "2026-01-01T00:00:02Z",
    }
    ask = RunTrace(
        id="ask",
        session_id="chat",
        outcome="completed",
        started_at=start,
        duration_ms=12,
        asked_question_ids=["question:1"],
        spans=[
            AgentSpan(
                agent="route",
                event_type="created",
                event_artifact_type="UserMsg",
                event_artifact_id="msg1",
                reads=[
                    _ref(
                        "msg1",
                        "UserMsg",
                        {"text": "unused?", "session_id": "chat"},
                        op_type="read",
                    )
                ],
                writes=[_ref("question:1", "PendingQuestion", question_v0)],
            ),
            AgentSpan(
                agent="k8s:human:Answer:0",
                event_type="updated",
                event_artifact_type="PendingQuestion",
                event_artifact_id="question:1",
                writes=[],
            ),
        ],
    )
    answer = RunTrace(
        id="answer",
        session_id="chat",
        outcome="completed",
        started_at=start + timedelta(seconds=2),
        duration_ms=15,
        resumed_question_id="question:1",
        resumed_question_ids=["question:1"],
        spans=[
            AgentSpan(
                agent="k8s:human:Answer:0",
                event_type="updated",
                event_artifact_type="PendingQuestion",
                event_artifact_id="question:1",
                reads=[
                    _ref(
                        "question:1",
                        "PendingQuestion",
                        question_v1,
                        version=1,
                        op_type="read",
                    )
                ],
                writes=[_ref("human:question:1", "Answer", {"text": "no"})],
                relations=[
                    RelationRef(
                        source_id="human:question:1",
                        relation="derived_from",
                        target_id="question:1",
                    )
                ],
            ),
            AgentSpan(
                agent="render",
                event_type="created",
                event_artifact_type="Report",
                event_artifact_id="rep1",
                writes=[
                    _ref("rep1", "K8sReport", {"text": "report body"}),
                    _ref("reply:1", "ChatReply", {"text": "Done: no"}),
                ],
            ),
        ],
    )
    # A later run reading the old answered question must not steal the answer.
    later = RunTrace(
        id="later",
        session_id="chat",
        outcome="completed",
        started_at=start + timedelta(seconds=5),
        spans=[
            AgentSpan(
                agent="history",
                event_type="created",
                event_artifact_type="UserMsg",
                event_artifact_id="msg2",
                reads=[
                    _ref(
                        "question:1",
                        "PendingQuestion",
                        question_v1,
                        version=1,
                        op_type="read",
                    ),
                    _ref(
                        "msg2",
                        "UserMsg",
                        {"text": "next", "session_id": "chat"},
                        op_type="read",
                    ),
                ],
            )
        ],
    )
    child = RunTrace(
        id="child",
        session_id="chat",
        parent_run_id="ask",
        branch="k8s",
        outcome="completed",
        started_at=start + timedelta(seconds=1),
        spans=[],
    )

    timeline = build_session_timeline("chat", [answer, child, ask, later])
    assert timeline["session_id"] == "chat"
    assert timeline["total_runs"] == 4
    assert "turn_count" not in timeline
    assert [run["run_id"] for run in timeline["runs"]] == [
        "ask",
        "child",
        "answer",
        "later",
    ]
    for run in timeline["runs"]:
        assert "turn_index" not in run
        assert "previous_run_id" not in run
        assert "turn_total" not in run

    ask_run, child_run, answer_run, later_run = timeline["runs"]
    assert ask_run["asked_question_ids"] == ["question:1"]
    assert ask_run["questions"][0]["role"] == "asked"
    assert ask_run["questions"][0]["status"] == "waiting"
    assert [m["text"] for m in ask_run["user_messages"]] == ["unused?"]
    assert child_run["parent_run_id"] == "ask"
    assert child_run["branch"] == "k8s"

    assert answer_run["resumed_question_ids"] == ["question:1"]
    assert answer_run["resumed_question_id"] == "question:1"
    q = answer_run["questions"][0]
    assert q["role"] == "resumed"
    assert q["status"] == "answered"
    assert q["asked_in_run_id"] == "ask"
    assert q["answered_in_run_id"] == "answer"
    assert q["resolution_data"] == {"approved": False}
    assert answer_run["answers"][0]["question_id"] == "question:1"
    assert answer_run["answers"][0]["text"] == "no"
    assert [m["text"] for m in answer_run["assistant_messages"]] == ["Done: no"]
    assert answer_run["spans"][0]["human_bridge"] is True

    # Later historical reads do not link to the old question/answer.
    assert later_run["resumed_question_ids"] == []
    assert later_run["questions"] == []
    assert [m["text"] for m in later_run["user_messages"]] == ["next"]

    final = timeline["questions"][0]
    assert final["status"] == "answered"
    assert final["asked_in_run_id"] == "ask"
    assert final["answered_in_run_id"] == "answer"
    assert final["answer_artifact_id"] == "human:question:1"


def test_timeline_links_explicit_question_ids_even_without_question_payloads():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    ask = RunTrace(
        id="ask",
        session_id="s",
        asked_question_ids=["q"],
        started_at=start,
    )
    answer = RunTrace(
        id="answer",
        session_id="s",
        resumed_question_ids=["q"],
        started_at=start + timedelta(seconds=1),
        spans=[AgentSpan(agent="bridge", writes=[])],
    )
    timeline = build_session_timeline("s", [ask, answer])
    q = timeline["questions"][0]
    assert q["id"] == "q"
    assert q["asked_in_run_id"] == "ask"
    assert q["answered_in_run_id"] == "answer"
    assert q["answered"] is True
    assert timeline["runs"][0]["questions"][0]["role"] == "asked"
    assert timeline["runs"][1]["questions"][0]["role"] == "resumed"


def test_timeline_legacy_traces_infer_answer_once():
    question_v0 = {
        "question": "Which namespace?",
        "kind": "clarify",
        "answered": False,
        "resolution": None,
        "resolution_data": None,
    }
    question_v1 = {
        **question_v0,
        "answered": True,
        "resolution": "prod",
        "resolved_at": "2026-01-01T00:00:02Z",
    }
    start = datetime(2026, 1, 1, tzinfo=UTC)
    ask = RunTrace(
        id="ask",
        session_id="chat",
        started_at=start,
        spans=[
            AgentSpan(
                agent="a",
                writes=[_ref("question:1", "PendingQuestion", question_v0)],
            )
        ],
    )
    answer = RunTrace(
        id="answer",
        session_id="chat",
        started_at=start + timedelta(seconds=2),
        spans=[
            AgentSpan(
                agent="bridge",
                reads=[
                    _ref(
                        "question:1",
                        "PendingQuestion",
                        question_v1,
                        version=1,
                        op_type="read",
                    )
                ],
            )
        ],
    )
    later = RunTrace(
        id="later",
        session_id="chat",
        started_at=start + timedelta(seconds=3),
        spans=[
            AgentSpan(
                agent="history",
                reads=[
                    _ref(
                        "question:1",
                        "PendingQuestion",
                        question_v1,
                        version=1,
                        op_type="read",
                    )
                ],
            )
        ],
    )
    timeline = build_session_timeline("chat", [ask, answer, later])
    q = timeline["questions"][0]
    assert q["asked_in_run_id"] == "ask"
    assert q["answered_in_run_id"] == "answer"
    assert q["resolution"] == "prod"
    assert timeline["runs"][1]["resumed_question_ids"] == ["question:1"]
    assert timeline["runs"][2]["resumed_question_ids"] == []


def test_timeline_handles_empty_and_explicit_approved_answer():
    assert build_session_timeline("s", []) == {
        "session_id": "s",
        "total_runs": 0,
        "runs": [],
        "questions": [],
        "first_at": "",
        "last_at": "",
    }
    start = datetime(2026, 1, 1, tzinfo=UTC)
    run = RunTrace(
        id="r",
        session_id="s",
        outcome="completed",
        started_at=start,
        resumed_question_id="q",
        spans=[
            AgentSpan(
                agent="bridge",
                reads=[
                    _ref(
                        "q",
                        "PendingQuestion",
                        {
                            "question": "Approve?",
                            "kind": "approval",
                            "answered": True,
                            "resolution_data": {"approved": True},
                        },
                        version=1,
                        op_type="read",
                    )
                ],
            )
        ],
    )
    timeline = build_session_timeline("s", [run])
    q = timeline["questions"][0]
    assert q["asked_in_run_id"] == ""
    assert q["answered_in_run_id"] == "r"
    assert q["resolution_data"] == {"approved": True}


def test_session_timeline_api_routes_and_scope_isolation(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "api.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="r1",
            session_id="s1",
            scope="ws1",
            outcome="completed",
            started_at=start,
            asked_question_ids=["q1"],
            spans=[
                AgentSpan(
                    agent="route",
                    event_type="created",
                    event_artifact_type="UserMsg",
                    event_artifact_id="m1",
                    reads=[
                        _ref(
                            "m1",
                            "UserMsg",
                            {"text": "hi", "session_id": "s1"},
                            op_type="read",
                        )
                    ],
                    writes=[
                        _ref(
                            "q1",
                            "PendingQuestion",
                            {"question": "Next?", "kind": "clarify", "answered": False},
                        )
                    ],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="r2",
            session_id="s1",
            scope="ws1",
            outcome="completed",
            started_at=start + timedelta(seconds=1),
            resumed_question_ids=["q1"],
            spans=[
                AgentSpan(
                    agent="reply",
                    writes=[_ref("human:q1", "Answer", {"text": "yes"})],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="foreign",
            session_id="s1",
            scope="ws2",
            outcome="completed",
            started_at=start,
        ),
    )
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    runs = client.get("/api/sessions/s1/runs")
    assert runs.status_code == 200
    run_items = runs.json()["items"]
    assert [item["id"] for item in run_items] == ["r1", "foreign", "r2"]
    assert "turn_index" not in run_items[0]

    timeline = client.get("/api/sessions/s1/timeline")
    assert timeline.status_code == 200
    data = timeline.json()
    assert data["total_runs"] == 3
    assert {run["run_id"] for run in data["runs"]} == {"foreign", "r1", "r2"}
    assert data["questions"][0]["answered"] is True
    assert data["questions"][0]["asked_in_run_id"] == "r1"
    assert data["questions"][0]["answered_in_run_id"] == "r2"

    assert client.get("/api/sessions/missing/timeline").status_code == 404
    assert client.get("/api/sessions/missing/runs").status_code == 404
    page = client.get("/sessions/s1")
    assert page.status_code == 200
    assert "api/sessions/" in page.text
    assert client.get("/sessions/missing").status_code == 404

    # A bound router never exposes another workspace's runs in the same session.
    scoped_app = FastAPI()
    scoped_app.include_router(create_trace_router(store, scope="ws1"))
    scoped = TestClient(scoped_app)
    scoped_data = scoped.get("/api/sessions/s1/timeline").json()
    assert [run["run_id"] for run in scoped_data["runs"]] == ["r1", "r2"]
    assert scoped.get("/sessions/s1").status_code == 200
    assert scoped.get("/api/sessions/foreign/timeline").status_code == 404


def test_timeline_run_excludes_unrelated_historical_pending_question_reads():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    old_question = {
        "question": "Old approval?",
        "kind": "approval",
        "answered": True,
        "resolution_data": {"approved": True},
    }
    current_question = {
        "question": "Current approval?",
        "kind": "approval",
        "answered": True,
        "resolution_data": {"approved": True},
    }
    answer = RunTrace(
        id="answer",
        session_id="s",
        outcome="completed",
        started_at=start,
        resumed_question_ids=["q-current"],
        spans=[
            AgentSpan(
                agent="approval:human:Decision:0",
                event_type="artifact_updated",
                event_artifact_type="PendingQuestion",
                event_artifact_id="q-current",
                reads=[
                    _ref(
                        "q-old-1",
                        "PendingQuestion",
                        old_question,
                        version=1,
                        op_type="read",
                    ),
                    _ref(
                        "q-old-2",
                        "PendingQuestion",
                        old_question,
                        version=1,
                        op_type="read",
                    ),
                    _ref(
                        "q-current",
                        "PendingQuestion",
                        current_question,
                        version=1,
                        op_type="read",
                    ),
                ],
                writes=[
                    _ref(
                        "human:q-current",
                        "Decision",
                        {"approved": True},
                        op_type="create",
                    )
                ],
            )
        ],
    )
    timeline = build_session_timeline("s", [answer])
    run = timeline["runs"][0]
    assert [q["id"] for q in run["questions"]] == ["q-current"]
    assert run["questions"][0]["role"] == "resumed"
    assert run["questions"][0]["answered_in_run_id"] == "answer"
    assert [a["question_id"] for a in run["answers"]] == ["q-current"]
