"""Trace analytics filters, artifact history, compare, bulk ops and HITL filters."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from reactifact.tools import ToolRun
from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    LLMCall,
    RelationRef,
    RunTrace,
    TraceStore,
)
from reactifact.tracing.web import create_trace_router


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _ref(
    artifact_id: str,
    data_type: str,
    data: dict[str, Any] | None = None,
    *,
    version: int = 0,
    op_type: str = "create",
) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        version=version,
        op_type=op_type,
        data_type=data_type,
        data=json.dumps(data) if data is not None else None,
    )


def _seed(store: TraceStore, trace: RunTrace) -> None:
    _run(store.export(trace))


def _client(store: TraceStore, *, scope: str | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(create_trace_router(store, scope=scope))
    return TestClient(app)


def test_trace_rollups_filters_and_sorts(tmp_path):
    store = TraceStore(str(tmp_path / "rollups.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="slow",
            session_id="s1",
            scope="ws",
            started_at=start,
            duration_ms=120.0,
            outcome="completed",
            spans=[
                AgentSpan(
                    agent="worker",
                    latency_ms=90.0,
                    error="boom",
                    llm_calls=[
                        LLMCall(
                            agent="worker",
                            prompt_tokens=10,
                            completion_tokens=5,
                        )
                    ],
                    tools=[
                        ToolRun(tool="a", latency_ms=1.0),
                        ToolRun(tool="b", latency_ms=2.0),
                    ],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="fast",
            session_id="s1",
            scope="ws",
            started_at=start + timedelta(seconds=1),
            duration_ms=10.0,
            outcome="completed",
            spans=[AgentSpan(agent="worker", latency_ms=5.0)],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="failed",
            session_id="s2",
            scope="other",
            started_at=start + timedelta(seconds=2),
            duration_ms=500.0,
            outcome="failed",
        ),
    )

    result = _run(store.query(scope="ws"))
    by_id = {item["id"]: item for item in result["items"]}
    assert by_id["slow"]["llm_calls"] == 1
    assert by_id["slow"]["tool_calls"] == 2
    assert by_id["slow"]["error_count"] == 1
    assert by_id["slow"]["max_span_ms"] == 90.0
    assert by_id["fast"]["llm_calls"] == 0
    assert result["stats"]["errors"] == 1

    errors = _run(store.query(scope="ws", has_errors=True))
    assert [item["id"] for item in errors["items"]] == ["slow"]
    clean = _run(store.query(scope="ws", has_errors=False))
    assert [item["id"] for item in clean["items"]] == ["fast"]
    assert [
        item["id"]
        for item in _run(store.query(scope="ws", agent="worker", sort="tokens")).get(
            "items", []
        )
    ] == [
        "slow",
        "fast",
    ]
    assert [item["id"] for item in _run(store.query(min_duration_ms=100))["items"]] == [
        "failed",
        "slow",
    ]
    assert [item["id"] for item in _run(store.query(min_tokens=10))["items"]] == [
        "slow"
    ]
    assert [item["id"] for item in _run(store.query(sort="tool_calls"))["items"]][
        0
    ] == "slow"
    assert [item["id"] for item in _run(store.query(sort="max_span_ms"))["items"]][
        0
    ] == "slow"
    all_stats = _run(store.query())
    assert all_stats["stats"]["errors"] == 2
    assert all_stats["stats"]["llm_calls"] == 1
    assert all_stats["stats"]["tool_calls"] == 2


def test_artifact_runs_history_api_and_scope(tmp_path):
    store = TraceStore(str(tmp_path / "artifacts.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="writer",
            session_id="s1",
            scope="ws",
            started_at=start,
            duration_ms=10.0,
            outcome="completed",
            asked_question_ids=["q-ask"],
            spans=[
                AgentSpan(
                    agent="writer",
                    event_artifact_id="event-1",
                    event_artifact_type="Event",
                    reads=[_ref("q1", "Question", {"q": "hi"}, op_type="read")],
                    writes=[
                        _ref("a1", "Answer", {"a": 1}, op_type="create"),
                        _ref("a1", "Answer", {"a": 2}, version=1, op_type="update"),
                    ],
                    relations=[
                        RelationRef(
                            source_id="a1",
                            relation="derived_from",
                            target_id="q1",
                            source_type="Answer",
                            target_type="Question",
                        )
                    ],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="reader",
            session_id="s1",
            scope="ws",
            started_at=start + timedelta(seconds=1),
            duration_ms=5.0,
            outcome="completed",
            spans=[
                AgentSpan(
                    agent="reader",
                    reads=[_ref("a1", "Answer", {"a": 2}, version=1, op_type="read")],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="foreign",
            session_id="s2",
            scope="other",
            started_at=start + timedelta(seconds=2),
            outcome="completed",
            spans=[AgentSpan(agent="x", writes=[_ref("a1", "Answer")])],
        ),
    )

    history = _run(store.artifact_runs("a1", scope="ws"))
    assert history["total"] == 2
    by_id = {item["id"]: item for item in history["items"]}
    roles = {o["role"] for o in by_id["writer"]["occurrences"]}
    assert {"write", "relation_source"} <= roles
    writer_writes = [o for o in by_id["writer"]["occurrences"] if o["role"] == "write"]
    assert max(o["version"] for o in writer_writes) == 1
    assert by_id["reader"]["occurrences"][0]["role"] == "read"
    assert _run(store.artifact_runs("a1", scope="other"))["total"] == 1
    # Run-level HITL question id is also an occurrence.
    q_hist = _run(store.artifact_runs("q-ask", scope="ws"))
    assert q_hist["total"] == 1
    assert q_hist["items"][0]["occurrences"][0]["role"] == "asked_question"

    client = _client(store)
    res = client.get("/api/artifacts/a1/runs", params={"scope": "ws"})
    assert res.status_code == 200
    assert res.json()["total"] == 2
    assert res.json()["items"][0]["id"] == "reader"
    scoped = _client(store, scope="other")
    assert scoped.get("/api/artifacts/a1/runs").json()["total"] == 1


def test_compare_api_and_fields_diff(tmp_path):
    from reactifact.tracing import TraceColumn

    store = TraceStore(str(tmp_path / "compare.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="left",
            session_id="s",
            started_at=start,
            duration_ms=10.0,
            outcome="completed",
            spans=[
                AgentSpan(
                    agent="a",
                    latency_ms=8.0,
                    llm_calls=[
                        LLMCall(
                            agent="a",
                            model="m1",
                            prompt_tokens=4,
                            completion_tokens=2,
                            response="old answer",
                        )
                    ],
                    writes=[_ref("shared", "Answer", {"text": "v0"})],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="right",
            session_id="s",
            started_at=start + timedelta(seconds=1),
            duration_ms=25.0,
            outcome="failed",
            spans=[
                AgentSpan(
                    agent="a",
                    latency_ms=20.0,
                    error="bad",
                    llm_calls=[
                        LLMCall(
                            agent="a",
                            model="m2",
                            prompt_tokens=8,
                            completion_tokens=3,
                            response="new answer",
                        )
                    ],
                    writes=[
                        _ref("shared", "Answer", {"text": "v1"}),
                        _ref("new", "Answer", {"text": "new"}),
                    ],
                )
            ],
        ),
    )
    columns = [
        TraceColumn(
            label="Answer",
            field="text",
            agent="a",
            type="Answer",
            direction="write",
        )
    ]
    app = FastAPI()
    app.include_router(create_trace_router(store, columns=columns))
    client = TestClient(app)
    data = client.get("/api/traces/left/compare", params={"with": "right"}).json()
    assert data["left"] == "left" and data["right"] == "right"
    assert data["summary"]["total_tokens"]["delta"] == 5
    assert data["summary"]["duration_ms"]["delta"] == 15.0
    assert data["summary"]["errors"]["delta"] == 1
    agents = {item["agent"]: item for item in data["agents"]}
    assert agents["a"]["status"] == "changed"
    assert data["artifacts"]["added"][0]["artifact_id"] == "new"
    assert data["artifacts"]["changed"][0]["artifact_id"] == "shared"
    assert data["llm_calls"]["response_changes"][0]["left_response"] == "old answer"
    assert data["fields_diff"]["Answer"] == {"left": "v0", "right": "new"}
    assert (
        client.get("/api/traces/left/compare", params={"with": "missing"}).status_code
        == 404
    )


def test_bulk_delete_and_export_selected(tmp_path):
    store = TraceStore(str(tmp_path / "bulk.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(3):
        _seed(
            store,
            RunTrace(
                id=f"r{index}",
                session_id="s",
                scope="ws",
                started_at=start + timedelta(seconds=index),
                outcome="completed",
            ),
        )
    _seed(
        store,
        RunTrace(id="foreign", session_id="s", scope="other", outcome="completed"),
    )
    client = _client(store, scope="ws")
    exported = client.get(
        "/api/traces/export",
        params=[("ids", "r0"), ("ids", "r1"), ("format", "jsonl")],
    )
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in exported.text.splitlines() if line]
    assert {item["id"] for item in lines} == {"r0", "r1"}

    deleted = client.post(
        "/api/traces/delete", json={"run_ids": ["r0", "r1", "foreign"]}
    )
    assert deleted.status_code == 200 and deleted.json()["deleted"] == 2
    remaining = _run(store.query(scope="ws"))
    assert [item["id"] for item in remaining["items"]] == ["r2"]
    assert _run(store.artifact_runs("missing"))["total"] == 0


def test_timeline_can_omit_heavy_details(tmp_path):
    store = TraceStore(str(tmp_path / "timeline.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="r1",
            session_id="s1",
            started_at=start,
            outcome="completed",
            writes=[_ref("w1", "Answer", {"text": "x"})],
            spans=[
                AgentSpan(
                    agent="a",
                    writes=[_ref("w1", "Answer", {"text": "x"})],
                    reads=[_ref("q1", "Question", {"text": "hi"})],
                )
            ],
        ),
    )
    client = _client(store)
    full = client.get("/api/sessions/s1/timeline").json()
    assert full["runs"][0]["writes"]
    light = client.get(
        "/api/sessions/s1/timeline",
        params={"include_artifacts": "false", "include_spans": "false"},
    ).json()
    run = light["runs"][0]
    assert run["writes"] == [] and run["reads"] == [] and run["relations"] == []
    assert run["spans"] == []
    assert light["questions"] == full["questions"]


def test_hitl_filters_by_agent_requester_answerer_and_wait(tmp_path):
    store = TraceStore(str(tmp_path / "hitl_filters.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    question = {
        "question": "Approve?",
        "kind": "approval",
        "answered": False,
        "resolution": None,
        "resolution_data": None,
    }
    _seed(
        store,
        RunTrace(
            id="ask",
            session_id="s1",
            outcome="completed",
            started_at=start,
            metadata={"user": "alice", "channel": "web"},
            asked_question_ids=["q1"],
            spans=[
                AgentSpan(
                    agent="gate",
                    writes=[_ref("q1", "PendingQuestion", question)],
                )
            ],
        ),
    )
    resolved = {
        **question,
        "answered": True,
        "resolution": "yes",
        "resolution_data": {"approved": True},
        "resolved_at": (start + timedelta(seconds=90)).isoformat(),
    }
    _seed(
        store,
        RunTrace(
            id="answer",
            session_id="s1",
            outcome="completed",
            started_at=start + timedelta(seconds=100),
            metadata={"answered_by": "bob", "channel": "telegram"},
            resumed_question_id="q1",
            resumed_question_ids=["q1"],
            spans=[
                AgentSpan(
                    agent="bridge",
                    reads=[
                        _ref(
                            "q1", "PendingQuestion", resolved, version=1, op_type="read"
                        )
                    ],
                    writes=[_ref("human:q1", "Answer", {"text": "yes"})],
                )
            ],
        ),
    )
    client = _client(store)
    assert client.get("/api/hitl", params={"agent": "gate"}).json()["total"] == 1
    assert client.get("/api/hitl", params={"agent": "nobody"}).json()["total"] == 0
    assert (
        client.get("/api/hitl", params={"requested_by": "alice"}).json()["total"] == 1
    )
    assert client.get("/api/hitl", params={"answered_by": "bob"}).json()["total"] == 1
    assert client.get("/api/hitl", params={"answered_by": "alice"}).json()["total"] == 0
    assert client.get("/api/hitl", params={"min_wait_ms": 50000}).json()["total"] == 1
    assert client.get("/api/hitl", params={"min_wait_ms": 95000}).json()["total"] == 0
