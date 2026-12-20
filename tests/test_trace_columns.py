"""Configurable trace columns: filters, related HITL runs and chat presets."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from reactifact.tracing import TraceColumn, chat_columns
from reactifact.tracing.columns import SpanArtifacts, extract_columns
from reactifact.tracing.models import AgentSpan, ArtifactRef, RunTrace
from reactifact.tracing.store import TraceStore


def _ref(
    artifact_id: str,
    data_type: str,
    data: dict | str | None,
    *,
    version: int = 0,
    op_type: str = "",
) -> ArtifactRef:
    if isinstance(data, dict):
        import json

        data = json.dumps(data)
    return ArtifactRef(
        artifact_id=artifact_id,
        version=version,
        op_type=op_type,
        data_type=data_type,
        data=data,
    )


def test_columns_ignore_delete_tombstones_empty_writes_and_op_types() -> None:
    spans = [
        SpanArtifacts(
            agent="agent",
            writes=[
                _ref(
                    "q1",
                    "Question",
                    {"text": "first"},
                    version=0,
                    op_type="create",
                ),
                _ref(
                    "q1",
                    "Question",
                    {"text": "tombstone"},
                    version=1,
                    op_type="delete",
                ),
                _ref("q1", "Question", "", version=2, op_type="update"),
            ],
        )
    ]
    column = TraceColumn(
        label="Q", type="Question", field="text", direction="write", index=-1
    )
    assert extract_columns(spans, [column])["Q"] == "first"

    only_creates = TraceColumn(
        label="Q",
        type="Question",
        field="text",
        direction="write",
        op_types=("create",),
    )
    assert extract_columns(spans, [only_creates])["Q"] == "first"

    only_updates = TraceColumn(
        label="Q",
        type="Question",
        field="text",
        direction="write",
        op_types=("update",),
    )
    assert extract_columns(spans, [only_updates])["Q"] == "—"


def test_columns_filter_agents_exclude_and_event_artifact() -> None:
    spans = [
        SpanArtifacts(
            agent="memory",
            reads=[
                _ref(
                    "old-question",
                    "Question",
                    {"text": "historical", "session_id": "s1"},
                    op_type="read",
                )
            ],
        ),
        SpanArtifacts(
            agent="route",
            event_artifact_id="current-question",
            event_artifact_type="Question",
            reads=[
                _ref(
                    "current-question",
                    "Question",
                    {"text": "this turn", "session_id": "s1"},
                    op_type="read",
                ),
                _ref(
                    "old-question",
                    "Question",
                    {"text": "historical", "session_id": "s1"},
                    op_type="read",
                ),
            ],
        ),
    ]
    event_col = TraceColumn(
        label="Q",
        type="Question",
        field="text",
        direction="read",
        event_artifact=True,
    )
    assert extract_columns(spans, [event_col])["Q"] == "this turn"

    agents_col = TraceColumn(
        label="Q",
        type="Question",
        field="text",
        direction="read",
        agents=("route", "memory"),
        exclude_agents=("memory",),
    )
    assert extract_columns(spans, [agents_col])["Q"] == "this turn"


def _store_with_hitl(tmp_path) -> TraceStore:
    store = TraceStore(str(tmp_path / "columns.db"))
    start = datetime(2026, 1, 1, tzinfo=UTC)
    question_v0 = {
        "question": "Approve refund?",
        "kind": "approval",
        "notes": {"order_id": "ORD-1"},
        "answered": False,
        "resolution": None,
        "resolution_data": None,
    }
    question_v1 = {
        **question_v0,
        "answered": True,
        "resolution": "yes, approve it",
        "resolution_data": {"approved": True},
        "resolved_at": "2026-01-01T00:00:02Z",
    }
    ask = RunTrace(
        id="ask",
        session_id="chat",
        outcome="completed",
        started_at=start,
        duration_ms=10,
        asked_question_ids=["q1"],
        spans=[
            AgentSpan(
                agent="route",
                event_type="created",
                event_artifact_type="UserMsg",
                event_artifact_id="user-1",
                reads=[
                    _ref(
                        "user-1",
                        "UserMsg",
                        {"text": "I'd like a refund for ORD-1", "session_id": "chat"},
                        op_type="read",
                    )
                ],
                writes=[
                    _ref(
                        "q1",
                        "PendingQuestion",
                        question_v0,
                        op_type="create",
                    )
                ],
            ),
            AgentSpan(
                agent="memory",
                event_type="created",
                event_artifact_type="Notes",
                event_artifact_id="notes-1",
                reads=[
                    _ref(
                        "user-0",
                        "UserMsg",
                        {"text": "old question", "session_id": "chat"},
                        op_type="read",
                    )
                ],
            ),
        ],
    )
    answer = RunTrace(
        id="answer",
        session_id="chat",
        outcome="completed",
        started_at=start + timedelta(seconds=2),
        duration_ms=20,
        resumed_question_id="q1",
        resumed_question_ids=["q1"],
        spans=[
            AgentSpan(
                agent="bridge",
                event_type="updated",
                event_artifact_type="PendingQuestion",
                event_artifact_id="q1",
                reads=[
                    _ref(
                        "q1",
                        "PendingQuestion",
                        question_v1,
                        version=1,
                        op_type="read",
                    )
                ],
                writes=[
                    _ref(
                        "human:q1",
                        "Answer",
                        {"text": "yes, approve it"},
                        op_type="create",
                    )
                ],
            ),
            AgentSpan(
                agent="render",
                event_type="created",
                event_artifact_type="Reply",
                event_artifact_id="reply-1",
                writes=[
                    _ref(
                        "reply-1",
                        "ChatReply",
                        {"text": "Refund approved."},
                        op_type="create",
                    )
                ],
            ),
        ],
    )
    asyncio.run(store.export_many([ask, answer]))
    return store


def test_related_run_scope_shows_question_on_ask_and_answer_rows(tmp_path) -> None:
    store = _store_with_hitl(tmp_path)
    question = TraceColumn(
        label="Question",
        type="UserMsg",
        field="text",
        direction="read",
        event_artifact=True,
        scope="related_run",
        follow="resumed_question",
    )
    user_reply = TraceColumn(
        label="User reply",
        type="PendingQuestion",
        field="resolution",
        direction="read",
        scope="related_run",
        follow="answered_question",
    )
    try:
        listed = asyncio.run(
            store.query(
                columns=[question, user_reply],
                sort="started_at",
                order="asc",
            )
        )
        by_id = {item["id"]: item for item in listed["items"]}
        assert by_id["ask"]["fields"]["Question"] == "I'd like a refund for ORD-1"
        assert by_id["answer"]["fields"]["Question"] == "I'd like a refund for ORD-1"
        assert by_id["ask"]["fields"]["User reply"] == "yes, approve it"
        assert by_id["answer"]["fields"]["User reply"] == "yes, approve it"
        assert (
            asyncio.run(store.field_values("answer", [question]))["Question"]
            == "I'd like a refund for ORD-1"
        )
    finally:
        store.close()


def test_chat_columns_are_derived_from_session_timeline(tmp_path) -> None:
    store = _store_with_hitl(tmp_path)
    columns = chat_columns()
    assert [column.field for column in columns] == [
        "user_message",
        "assistant_message",
        "hitl_question",
        "hitl_answer",
    ]
    custom = chat_columns(
        only=("user_message", "hitl_answer"),
        labels={"user_message": "User"},
    )
    assert [column.label for column in custom] == ["User", "HITL answer"]
    with pytest.raises(ValueError, match="unknown chat column"):
        chat_columns(only=("nope",))
    try:
        listed = asyncio.run(
            store.query(columns=columns, sort="started_at", order="asc")
        )
        by_id = {item["id"]: item for item in listed["items"]}
        ask_fields = by_id["ask"]["fields"]
        answer_fields = by_id["answer"]["fields"]
        assert ask_fields["User message"] == "I'd like a refund for ORD-1"
        assert ask_fields["Assistant message"] == "—"
        assert ask_fields["HITL question"] == "Approve refund?"
        assert ask_fields["HITL answer"] == "—"
        assert answer_fields["HITL question"] == "Approve refund?"
        assert answer_fields["HITL answer"] == "yes, approve it"
        assert answer_fields["Assistant message"] == "Refund approved."
    finally:
        store.close()
