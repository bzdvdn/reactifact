"""Postgres trace sink exercised through a small in-memory psycopg fake."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import types
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from reactifact.tracing import chat_columns
from reactifact.tracing.columns import TraceColumn
from reactifact.tracing.models import (
    AgentSpan,
    ArtifactRef,
    LLMCall,
    RunTrace,
)
from reactifact.tracing.postgres import PostgresStore
from reactifact.tracing.retention import RetentionPolicy


class _State:
    def __init__(self) -> None:
        self.handler: Any = lambda sql, args: []
        self.rowcount = 1
        self.commits = 0
        self.closes = 0
        self.connects = 0
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.raw_executed: list[tuple[str, tuple[Any, ...]]] = []
        self.executemany_calls: list[tuple[str, int]] = []
        self.raw_executemany_calls: list[tuple[str, int]] = []


_SCHEMA_TABLE_RE = re.compile(
    r'"[A-Za-z_][A-Za-z0-9_]*"\.'
    r'"(runs|spans|tags|run_tags|hitl_questions|quarantine_items)"'
)


def _legacy_sql(sql: str) -> str:
    return _SCHEMA_TABLE_RE.sub(r"\1", sql)


def _install_fake_psycopg(monkeypatch: Any, state: _State) -> None:
    class FakeCursor:
        def __init__(self) -> None:
            self.rows: list[tuple[Any, ...]] = []
            self.rowcount = 0

        async def __aenter__(self) -> FakeCursor:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            state.raw_executed.append((sql, tuple(args)))
            sql = _legacy_sql(sql)
            self.rows = list(state.handler(sql, args))
            self.rowcount = state.rowcount
            state.executed.append((sql, tuple(args)))

        async def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
            state.raw_executemany_calls.append((sql, len(rows)))
            sql = _legacy_sql(sql)
            state.executemany_calls.append((sql, len(rows)))
            for params in rows:
                await self.execute(sql, params)

        async def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self.rows)

        async def fetchone(self) -> tuple[Any, ...] | None:
            return self.rows[0] if self.rows else None

    class FakeConnection:
        @classmethod
        async def connect(cls, dsn: str) -> FakeConnection:
            state.connects += 1
            return cls()

        def cursor(self) -> FakeCursor:
            return FakeCursor()

        async def commit(self) -> None:
            state.commits += 1

        async def close(self) -> None:
            state.closes += 1

    psycopg = types.ModuleType("psycopg")
    psycopg.AsyncConnection = FakeConnection  # type: ignore[attr-defined]
    types_mod = types.ModuleType("psycopg.types")
    json_mod = types.ModuleType("psycopg.types.json")
    json_mod.Jsonb = lambda value: value  # type: ignore[attr-defined]
    types_mod.json = json_mod  # type: ignore[attr-defined]
    psycopg.types = types_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.types", types_mod)
    monkeypatch.setitem(sys.modules, "psycopg.types.json", json_mod)


def _row_for_query(now: datetime) -> tuple[Any, ...]:
    return (
        "run1",
        "sess1",
        "scope1",
        "parent1",
        "main",
        {"m": "v"},
        now,
        12.34,
        "completed",
        5,
        6,
        3,
        "q-prev",
        ["ask-1"],
        ["resume-1"],
        1,
        2,
        0,
        1.0,
    )


def test_postgres_store_schema_export_prune_scopes_stats_and_deletes(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if sql.startswith("SELECT id, outcome, started_at FROM runs"):
            return [
                ("r1", "completed", now),
                ("r2", "failed", now),
                ("r3", "completed", now),
            ]
        if sql == "SELECT run_id, tag FROM run_tags":
            return [("r1", "keep")]
        if sql.startswith("SELECT DISTINCT scope"):
            return [("scope-a",), ("scope-b",)]
        if sql.startswith("SELECT scope, COUNT(*)"):
            return [("scope-a", 2, 1, 10, 20, 3.14, now)]
        if sql.startswith("SELECT 1 FROM runs WHERE id"):
            return [] if args == ("missing",) else [(1,)]
        if sql.startswith("SELECT id FROM runs WHERE session_id"):
            return [] if args == ("none",) else [("r1",), ("r2",)]
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db", max_runs=2)
    assert store.max_runs == 2 and store.column_scan_limit == 1000
    asyncio.run(store._ensure_schema())
    asyncio.run(store._ensure_schema())  # already ready early return

    trace = RunTrace(
        id="r1",
        session_id="sess1",
        scope="scope-a",
        metadata={"k": "v"},
        outcome="completed",
        trace_truncated=True,
        duration_ms=1.5,
        spans=[
            AgentSpan(
                agent="a",
                event_type="created",
                event_artifact_type="Q",
                event_artifact_id="q1",
                latency_ms=1.0,
                started_at=now,
                reads=[ArtifactRef(artifact_id="q1", data_type="Q")],
                writes=[ArtifactRef(artifact_id="a1", data_type="A")],
                llm_calls=[LLMCall(provider="p", prompt_tokens=2, completion_tokens=3)],
            )
        ],
    )
    trace.resumed_question_id = "q-exp"
    trace.asked_question_ids = ["q-ask"]
    trace.resumed_question_ids = ["q-exp"]
    asyncio.run(store.export(trace))
    insert_sql = next(sql for sql, _ in state.executed if "INSERT INTO runs" in sql)
    assert "asked_question_ids" in insert_sql and "resumed_question_ids" in insert_sql
    assert "turn_index" not in insert_sql
    assert any("INSERT INTO spans" in sql for sql, _ in state.executed)

    assert asyncio.run(store.prune(keep=1, scope="scope-a")) >= 0
    assert asyncio.run(store.prune(keep=1, dry_run=True)) >= 0
    assert asyncio.run(store.prune()) >= 0
    store.retention = RetentionPolicy(max_runs=None, max_age_days=None)
    assert asyncio.run(store._prune_cur(object())) == 0

    assert asyncio.run(store.scopes()) == ["scope-a", "scope-b"]
    stats = asyncio.run(store.scope_stats())
    assert stats[0]["scope"] == "scope-a" and stats[0]["duration_ms"] == 3.1
    assert asyncio.run(store.delete_run("missing")) is False
    assert asyncio.run(store.delete_run("r1")) is True
    assert asyncio.run(store.delete_session("none")) == 0
    assert asyncio.run(store.delete_session("sess1")) == 2
    assert state.commits > 0


def test_postgres_store_pools_and_reuses_connections(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT COUNT(*), COALESCE(SUM(duration_ms)"):
            return [(0, 0, 0, 0, 0, 0, 0)]
        return []

    state.handler = handler

    async def scenario() -> None:
        store = PostgresStore("postgresql://test/db", max_connections=2)
        await store._ensure_schema()
        await store.query()
        await store.query()
        await store.scopes()
        # One connection served the schema and every read: no per-call connect.
        assert state.connects == 1
        await store.aclose()
        assert state.closes == state.connects

    asyncio.run(scenario())


def test_postgres_store_query_columns_children_get_and_field_values(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    span_row = (
        "agent",
        "created",
        "Question",
        1.0,
        None,
        now,
        [
            {
                "artifact_id": "q1",
                "version": 1,
                "data_type": "Question",
                "data": '{"q": "hi"}',
            }
        ],
        [
            {
                "artifact_id": "a1",
                "version": 2,
                "data_type": "Answer",
                "data": '{"a": "yo"}',
            }
        ],
        [],
        [{"provider": "p", "model": "m", "prompt_tokens": 2, "completion_tokens": 3}],
        [],
        [],
        "q1",
        {},
        [],
        "stage-a",
    )
    run_row = (
        "run1",
        "sess1",
        "scope1",
        "parent1",
        "main",
        {"m": "v"},
        now,
        12.34,
        "completed",
        True,
        [],
        "inv1",
        "iscope1",
        "ikey1",
        "q-prev",
        ["ask-1"],
        ["resume-1"],
    )

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if sql.startswith("SELECT COUNT(*), COALESCE(SUM(duration_ms)"):
            return [(1, 12.34, 5, 6, 0, 1, 0)]
        if sql.startswith("SELECT id, session_id, scope, parent_run_id"):
            return [_row_for_query(now)]
        if sql.startswith("SELECT rt.run_id, rt.tag"):
            return [("run1", "tag1", "note1", "red")]
        if sql.startswith("SELECT run_id, agent, reads, writes, event_artifact_id") or (
            "ROW_NUMBER() OVER (PARTITION BY run_id" in sql
        ):
            ids = args[0] if args and isinstance(args[0], (list, tuple)) else ["run1"]
            return [
                (
                    rid,
                    "agent",
                    [
                        {
                            "artifact_id": "q1",
                            "version": 1,
                            "data_type": "Question",
                            "data": '{"q": "hi"}',
                        }
                    ],
                    [
                        {
                            "artifact_id": "a1",
                            "version": 2,
                            "data_type": "Answer",
                            "data": '{"a": "yo"}',
                        }
                    ],
                    "q1",
                    "Question",
                    [],
                )
                for rid in ids
            ]
        if sql.startswith("SELECT id, session_id, started_at, outcome"):
            if args == ("missing",):
                return []
            if args == ("run1",):
                return [
                    (
                        "run1",
                        "sess1",
                        now,
                        "completed",
                        ["ask-1"],
                        ["resume-1"],
                        "q-prev",
                    )
                ]
            return [
                ("run0", "sess1", now, "completed", [], [], ""),
                ("run1", "sess1", now, "completed", ["ask-1"], ["resume-1"], "q-prev"),
                ("run2", "sess1", now, "completed", [], [], ""),
            ]
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id"
        ) is False and sql.startswith("SELECT agent, event_type"):
            return [span_row]
        if sql.startswith("SELECT COUNT(*) FROM spans WHERE run_id"):
            return [(3,)]
        if sql.startswith("SELECT rt.tag, rt.note, COALESCE(t.color, ''),"):
            return [("tag1", "note1", "red", now, now)]
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id"
        ) is False and sql.startswith("SELECT id, session_id, scope"):
            return [run_row]
        if sql.startswith("SELECT session_id FROM runs WHERE id"):
            return [("sess1",)] if args == ("run1",) else []
        if sql.startswith("SELECT agent, event_type, event_artifact_type"):
            return [span_row]
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata, started_at, duration_ms, outcome, truncated"
        ):
            return [run_row] if args == ("run1",) else []
        return []

    state.handler = handler
    store = PostgresStore(
        "postgresql://test/db",
        max_runs=2,
        column_scan_limit=1,
        max_session_runs=2,
    )
    # avoid schema statement noise on the first call
    state.handler = lambda sql, args: (
        [] if "CREATE" in sql or "ALTER" in sql else handler(sql, args)
    )

    columns = [
        TraceColumn(
            label="Q", field="q", agent="agent", type="Question", scope="session"
        ),
        TraceColumn(
            label="A", field="a", agent="agent", type="Answer", direction="write"
        ),
        TraceColumn(
            label="E",
            field="q",
            agent="agent",
            type="Question",
            direction="read",
            event_artifact=True,
        ),
    ]
    result = asyncio.run(
        store.query(
            session_id="sess1",
            scope="scope1",
            outcome="completed",
            branch="main",
            parent_run_id="parent1",
            tags=["tag1", "tag2"],
            tag_mode="all",
            q="hi%",
            sort="spans",
            order="asc",
            columns=columns,
            limit=10,
            offset=0,
        )
    )
    assert result["total"] == 1
    assert result["stats"]["runs"] == 1
    item = result["items"][0]
    assert item["id"] == "run1" and item["tags"][0]["tag"] == "tag1"
    assert item["fields"]["Q"] == "hi" and item["fields"]["A"] == "yo"
    assert item["fields"]["E"] == "hi"
    assert item["fields_truncated"] is True
    assert item["resumed_question_id"] == "q-prev"
    assert item["asked_question_ids"] == ["ask-1"]
    assert item["resumed_question_ids"] == ["resume-1"]
    assert "turn_index" not in item

    # tags=any, default sort/order, no columns, no rows branch for tags
    result2 = asyncio.run(
        store.query(
            tags=["x"],
            tag_mode="any",
            sort="unknown",
            order="desc",
            columns=None,
            q=None,
        )
    )
    assert result2["items"][0]["fields"] == {}
    # query with zero runs
    old_handler = state.handler
    state.handler = lambda sql, args: (
        []
        if "CREATE" in sql or "ALTER" in sql
        else (
            [(0, 0, 0, 0, 0, 0, 0)]
            if sql.startswith("SELECT COUNT(*), COALESCE")
            else []
        )
    )
    empty = asyncio.run(store.query())
    assert empty["items"] == [] and empty["total"] == 0
    state.handler = old_handler

    children = asyncio.run(store.children("parent1", limit=5, offset=1))
    assert len(children) == 1

    # get: missing and found
    state.handler = lambda sql, args: [] if "CREATE" in sql or "ALTER" in sql else []
    assert asyncio.run(store.get("missing")) is None

    def get_handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata, started_at, duration_ms, outcome, truncated"
        ):
            return [run_row]
        if sql.startswith("SELECT COUNT(*) FROM spans WHERE run_id"):
            return [(3,)]
        if sql.startswith("SELECT agent, event_type, event_artifact_type"):
            return [span_row]
        if sql.startswith("SELECT rt.tag, rt.note, COALESCE(t.color, ''),"):
            return [("tag1", "note1", "red", now, now)]
        if sql.startswith("SELECT session_id FROM runs WHERE id"):
            return [("sess1",)] if args == ("run1",) else []
        if sql.startswith("SELECT run_id, agent, reads, writes, event_artifact_id") or (
            "ROW_NUMBER() OVER (PARTITION BY run_id" in sql
        ):
            ids = args[0] if args and isinstance(args[0], (list, tuple)) else ["run1"]
            return [
                (
                    rid,
                    "agent",
                    [
                        {
                            "artifact_id": "q1",
                            "version": 1,
                            "data_type": "Question",
                            "data": '{"q": "hi"}',
                        }
                    ],
                    [
                        {
                            "artifact_id": "a1",
                            "version": 2,
                            "data_type": "Answer",
                            "data": '{"a": "yo"}',
                        }
                    ],
                    "q1",
                    "Question",
                    [],
                )
                for rid in ids
            ]
        if sql.startswith("SELECT id, session_id, started_at, outcome"):
            if args == ("missing",):
                return []
            return [
                ("run0", "sess1", now, "completed", [], [], ""),
                ("run1", "sess1", now, "completed", ["ask-1"], ["resume-1"], "q-prev"),
                ("run2", "sess1", now, "completed", [], [], ""),
            ]
        return []

    state.handler = get_handler
    got = asyncio.run(store.get("run1", span_limit=1, span_offset=0))
    assert got is not None and got.id == "run1"
    assert got.trace_truncated is True and got.has_more_spans is True
    assert got.spans[0].agent == "agent" and got.spans[0].stage == "stage-a"
    assert got.annotations[0].tag == "tag1"
    assert got.invocation_id == "inv1" and got.idempotency_key == "ikey1"
    assert got.resumed_question_id == "q-prev"
    assert got.asked_question_ids == ["ask-1"]
    assert got.resumed_question_ids == ["resume-1"]
    assert "resumed question" in got.to_text()
    got_all = asyncio.run(store.get("run1", span_limit=None))
    assert got_all is not None

    assert asyncio.run(store.field_values("run1", [])) == {}
    assert asyncio.run(store.field_values("missing", columns)) == {}
    vals = asyncio.run(store.field_values("run1", columns))
    assert vals["Q"] == "hi" and vals["A"] == "yo"


def test_postgres_store_sessions_tags_and_annotations(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT COUNT(DISTINCT session_id)"):
            return [(2,)]
        if sql.startswith("SELECT session_id, COUNT(*) AS runs"):
            return [
                ("sess1", 2, 12.34, 5, 6, now, now),
                ("sess2", 1, 1.0, 0, 0, now, now),
            ]
        if sql.startswith("SELECT t.name, t.color, COUNT(rt.run_id)"):
            return [("bug", "red", 2, now), ("old", "", 0, "2026-01-01")]
        if sql.startswith("SELECT id FROM runs WHERE id IN"):
            return [] if args == ("missing",) else [("r1",), ("r2",)]
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db")
    sessions = asyncio.run(store.sessions(scope="s", q="sess%", limit=10, offset=0))
    assert sessions["total"] == 2 and sessions["items"][1]["session_id"] == "sess2"
    sessions_all = asyncio.run(store.sessions())
    assert sessions_all["total"] == 2

    tags = asyncio.run(store.list_tags())
    assert tags[0]["name"] == "bug" and tags[1]["created_at"] == "2026-01-01"

    assert asyncio.run(store.tag_runs([], "bug")) == 0
    assert asyncio.run(store.tag_runs(["r1"], "  ")) == 0
    assert asyncio.run(store.tag_runs(["missing"], "bug")) == 0
    state.rowcount = 2
    assert (
        asyncio.run(store.tag_runs(["r1", "r2"], " bug ", note="n", color="red")) == 4
    )
    assert asyncio.run(store.untag_runs([], "bug")) == 0
    assert asyncio.run(store.untag_runs(["r1", "r2"], "bug")) == 2
    asyncio.run(store.rename_tag("", "new"))
    asyncio.run(store.rename_tag("same", "same"))
    asyncio.run(store.rename_tag("old", "new"))
    asyncio.run(store.set_tag_color("bug", "blue"))
    asyncio.run(store.delete_tag("bug"))
    assert state.commits > 0


def test_postgres_hitl_ledger_export_and_query(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    question = {
        "question": "Approve?",
        "kind": "approval",
        "answered": False,
        "resolution": None,
        "resolution_data": None,
    }
    ledger_row = (
        "ws",
        "s1",
        "q1",
        "approval",
        "Approve?",
        {"x": "1"},
        {"type": "object"},
        1,
        "ask",
        "agent",
        "completed",
        now.isoformat(),
        "answer",
        ["answer"],
        "completed",
        now.isoformat(),
        "human:q1",
        "yes",
        {"approved": True},
        now.isoformat(),
        500.0,
        "",
        "alice",
        "web",
        "bob",
        "api",
        now.isoformat(),
    )

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT scope, session_id, question_id"):
            return [ledger_row] if "ORDER BY" in sql else []
        if sql.startswith("SELECT COUNT(*), COALESCE(SUM(CASE WHEN answered"):
            return [(1, 0, 1, 0, 1, 250.0)]
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db")

    def trace(trace_id: str, *, resumed: bool = False) -> RunTrace:
        return RunTrace(
            id=trace_id,
            session_id="s1",
            scope="ws",
            outcome="completed",
            started_at=now,
            metadata={"user": "alice"},
            asked_question_ids=[] if resumed else ["q1"],
            resumed_question_ids=["q1"] if resumed else [],
            spans=[
                AgentSpan(
                    agent="agent",
                    writes=[
                        ArtifactRef(
                            artifact_id="q1",
                            data_type="PendingQuestion",
                            data=json.dumps(question),
                        )
                    ],
                )
            ],
        )

    asyncio.run(store.export(trace("ask")))
    assert any("INSERT INTO hitl_questions" in sql for sql, _ in state.executed)
    # Second export exercises the UPDATE branch for existing ledger rows.
    state.handler = lambda sql, args: (
        []
        if "CREATE" in sql or "ALTER" in sql
        else (
            [
                (
                    "ws",
                    "s1",
                    "q1",
                    "approval",
                    "Approve?",
                    {"x": "1"},
                    {"type": "object"},
                    0,
                    "ask",
                    "agent",
                    "completed",
                    now.isoformat(),
                    "",
                    [],
                    "",
                    "",
                    "",
                    None,
                    {},
                    None,
                    None,
                    "",
                    "alice",
                    "",
                    "",
                    "",
                    now.isoformat(),
                )
            ]
            if sql.startswith("SELECT scope, session_id, question_id")
            and "ORDER BY" not in sql
            else []
        )
    )
    asyncio.run(store.export(trace("answer", resumed=True)))
    assert any("UPDATE hitl_questions SET" in sql for sql, _ in state.executed)

    state.handler = handler
    result = asyncio.run(
        store.hitl_questions(
            scope="ws", session_id="s1", status="answered", kind="approval", q="Appro"
        )
    )
    assert result["total"] == 1
    assert result["stats"]["answered"] == 1
    item = result["items"][0]
    assert item["id"] == "q1"
    assert item["status"] == "answered"
    assert item["resolution_data"] == {"approved": True}
    assert item["answered_in_run_ids"] == ["answer"]
    assert item["wait_ms"] == 500.0


def test_postgres_quarantine_projection_and_disposition(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    marker_id = "quarantine:pay:positive:pay:1:1"
    marker = {
        "expectation_id": "positive",
        "artifact_id": "pay:1",
        "artifact_type": "Payment",
        "artifact_type_id": "Payment",
        "artifact_version": 1,
        "reason": "must be positive",
        "owner": "team:payments",
        "manifest_sha256": "manifest-1",
        "propagated_from": "",
        "aggregate": "",
    }
    row = (
        "ws",
        "s1",
        marker_id,
        "positive",
        "pay:1",
        "Payment",
        "Payment",
        1,
        "must be positive",
        "team:payments",
        "manifest-1",
        "",
        "",
        "ask",
        "pay",
        now.isoformat(),
        "",
        "",
        "",
        "",
        "",
        now.isoformat(),
    )
    state.handler = lambda sql, args: [] if ("CREATE" in sql or "ALTER" in sql) else []

    async def scenario() -> None:
        store = PostgresStore("postgresql://test/db")
        await store.export(
            RunTrace(
                id="ask",
                session_id="s1",
                scope="ws",
                outcome="completed",
                started_at=now,
                spans=[
                    AgentSpan(
                        agent="pay",
                        writes=[
                            ArtifactRef(
                                artifact_id=marker_id,
                                data_type="QuarantineMarker",
                                data=json.dumps(marker),
                            )
                        ],
                    )
                ],
            )
        )
        assert any("INSERT INTO quarantine_items" in sql for sql, _ in state.executed)

        def query_handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
            if "CREATE" in sql or "ALTER" in sql:
                return []
            if sql.startswith(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN disposition = ''"
            ):
                return [(1, 1, 0, 0, 0, 0, 0, 1)]
            if sql.startswith("SELECT scope, session_id, marker_id"):
                return [row]
            return []

        state.handler = query_handler
        result = await store.quarantine_queue(
            scope="ws", status="unresolved", owner="team:payments", q="positive"
        )
        assert result["total"] == 1
        assert result["stats"]["unresolved"] == 1
        item = result["items"][0]
        assert item["id"] == marker_id
        assert item["owner"] == "team:payments"
        assert item["status"] == "unresolved"
        assert item["age_ms"] is not None

        def action_handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
            if sql.startswith("SELECT scope, session_id, marker_id"):
                return [row]
            return []

        state.handler = action_handler
        updated = await store.record_quarantine_disposition(
            marker_id,
            disposition="acknowledged",
            actor="ops",
            reason="triaged",
            note="ok",
            scope="ws",
            session_id="s1",
        )
        assert updated is not None
        assert updated["status"] == "acknowledged"
        assert updated["disposition_actor"] == "ops"
        assert any(
            "UPDATE quarantine_items SET disposition = %s" in sql
            for sql, _ in state.executed
        )

    asyncio.run(scenario())


def test_postgres_prune_uses_sql_fast_path(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if sql.startswith("SELECT COUNT(*) FROM runs WHERE"):
            return [(1,)]
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db", max_runs=2)
    assert asyncio.run(store.prune()) == 1
    executed = [sql for sql, _ in state.executed]
    assert any("SELECT COUNT(*) FROM runs WHERE" in sql for sql in executed)
    assert any("OFFSET %s" in sql for sql in executed)
    assert not any(
        "SELECT id, outcome, started_at FROM runs" in sql for sql in executed
    )

    # A dry run counts without issuing deletes.
    state.executed.clear()
    assert asyncio.run(store.prune(dry_run=True)) == 1
    assert not any("DELETE FROM runs" in sql for sql, _ in state.executed)


def test_postgres_export_many_batches_runs_and_spans(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    state.handler = lambda sql, args: [] if ("CREATE" in sql or "ALTER" in sql) else []
    store = PostgresStore("postgresql://test/db", max_runs=200)

    def trace(rid: str) -> RunTrace:
        return RunTrace(
            id=rid,
            session_id="s1",
            outcome="completed",
            spans=[
                AgentSpan(
                    agent="a",
                    reads=[ArtifactRef(artifact_id="a1", data_type="T")],
                )
            ],
        )

    asyncio.run(store._ensure_schema())
    before = state.commits
    asyncio.run(store.export_many([trace("r1"), trace("r2")]))
    runs = [n for sql, n in state.executemany_calls if "INSERT INTO runs" in sql]
    spans = [n for sql, n in state.executemany_calls if "INSERT INTO spans" in sql]
    assert runs == [2] and spans == [2]
    assert state.commits == before + 1


def test_postgres_get_many_batches_runs_spans_and_annotations(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    run_row = (
        "run1",
        "sess1",
        "scope1",
        "parent1",
        "main",
        {"m": "v"},
        now,
        12.34,
        "completed",
        True,
        [],
        "inv1",
        "iscope1",
        "ikey1",
        "q-prev",
        ["ask-1"],
        ["resume-1"],
    )
    span_row = (
        "run1",
        "agent",
        "created",
        "Question",
        1.0,
        None,
        now,
        [],
        [],
        [],
        [],
        [],
        [],
        "q1",
        {},
        [],
        "stage-a",
    )

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT id, session_id, scope") and "ANY(%s)" in sql:
            return [run_row]
        if sql.startswith("SELECT run_id, agent, event_type") and "ANY(%s)" in sql:
            return [span_row]
        if sql.startswith("SELECT rt.run_id, rt.tag") and "ANY(%s)" in sql:
            return [("run1", "tag1", "note", "red", now, now)]
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db")
    assert asyncio.run(store.get_many([])) == []
    got = asyncio.run(store.get_many(["run1", "missing", "run1"], span_limit=1))
    assert len(got) == 1
    trace = got[0]
    assert trace.id == "run1" and trace.scope == "scope1"
    assert trace.spans[0].agent == "agent" and trace.span_total == 1
    assert trace.annotations[0].tag == "tag1"
    assert trace.resumed_question_ids == ["resume-1"]

    state.executed.clear()
    short = asyncio.run(store.get_many(["run1"], span_limit=0))
    assert short[0].spans == []
    assert not any("FROM spans WHERE run_id = ANY" in sql for sql, _ in state.executed)


def test_postgres_columns_related_run_and_chat_timeline(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    later = now + timedelta(seconds=2)

    def ref(
        artifact_id: str,
        data_type: str,
        data: dict[str, Any],
        *,
        version: int = 0,
        op_type: str = "read",
    ) -> dict[str, Any]:
        return {
            "artifact_id": artifact_id,
            "version": version,
            "op_type": op_type,
            "data_type": data_type,
            "data": json.dumps(data),
        }

    question_v0 = {
        "question": "Approve refund?",
        "kind": "approval",
        "answered": False,
        "resolution": None,
        "resolution_data": None,
    }
    question_v1 = {
        **question_v0,
        "answered": True,
        "resolution": "yes, approve it",
        "resolution_data": {"approved": True},
    }
    spans = [
        (
            "ask",
            "route",
            [
                ref(
                    "user-1",
                    "UserMsg",
                    {"text": "I'd like a refund", "session_id": "s"},
                )
            ],
            [ref("q1", "PendingQuestion", question_v0, op_type="create")],
            "user-1",
            "UserMsg",
            [],
        ),
        (
            "answer",
            "bridge",
            [ref("q1", "PendingQuestion", question_v1, version=1)],
            [
                ref(
                    "human:q1",
                    "Answer",
                    {"text": "yes, approve it"},
                    op_type="create",
                ),
                ref(
                    "reply-1",
                    "ChatReply",
                    {"text": "Refund approved."},
                    op_type="create",
                ),
            ],
            "q1",
            "PendingQuestion",
            [],
        ),
    ]
    run_rows = [
        (
            "ask",
            "s",
            "",
            "",
            "",
            {},
            now,
            10.0,
            "completed",
            0,
            0,
            1,
            "",
            ["q1"],
            [],
            0,
            0,
            0,
            0.0,
        ),
        (
            "answer",
            "s",
            "",
            "",
            "",
            {},
            later,
            20.0,
            "completed",
            0,
            0,
            1,
            "q1",
            [],
            ["q1"],
            0,
            0,
            0,
            0.0,
        ),
    ]
    meta_rows = [
        ("ask", "s", now, "completed", ["q1"], [], ""),
        ("answer", "s", later, "completed", [], ["q1"], "q1"),
    ]

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT COUNT(*), COALESCE(SUM(duration_ms)"):
            return [(2, 30.0, 0, 0, 0, 0, 0)]
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata"
        ):
            return run_rows
        if sql.startswith("SELECT rt.run_id, rt.tag"):
            return []
        if (
            sql.startswith("SELECT run_id, agent, reads, writes, event_artifact_id")
            or "ROW_NUMBER() OVER (PARTITION BY run_id" in sql
        ):
            return spans
        if sql.startswith("SELECT id, session_id, started_at, outcome"):
            return meta_rows
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db")
    columns = [
        *chat_columns(),
        TraceColumn(
            label="Question",
            type="UserMsg",
            field="text",
            direction="read",
            event_artifact=True,
            scope="related_run",
            follow="resumed_question",
        ),
    ]
    result = asyncio.run(store.query(columns=columns, sort="started_at", order="asc"))
    by_id = {item["id"]: item for item in result["items"]}
    assert by_id["ask"]["fields"]["HITL question"] == "Approve refund?"
    assert by_id["answer"]["fields"]["HITL question"] == "Approve refund?"
    assert by_id["answer"]["fields"]["HITL answer"] == "yes, approve it"
    assert by_id["answer"]["fields"]["Assistant message"] == "Refund approved."
    assert by_id["answer"]["fields"]["Question"] == "I'd like a refund"


def test_postgres_artifact_history_bulk_delete_and_query_filters(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def span_row(run_id: str, artifact_id: str) -> tuple[Any, ...]:
        return (
            run_id,
            "agent",
            [
                {
                    "artifact_id": artifact_id,
                    "version": 1,
                    "data_type": "Answer",
                    "op_type": "read",
                    "data": '{"a": 1}',
                }
            ],
            [
                {
                    "artifact_id": artifact_id,
                    "version": 2,
                    "data_type": "Answer",
                    "op_type": "create",
                    "data": '{"a": 2}',
                }
            ],
            [
                {
                    "source_id": artifact_id,
                    "relation": "derived_from",
                    "target_id": "q1",
                    "source_type": "Answer",
                    "target_type": "Question",
                }
            ],
            artifact_id,
            "Answer",
        )

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "ALTER" in sql:
            return []
        if sql.startswith("SELECT COUNT(*) FROM runs WHERE (EXISTS"):
            return [(1,)]
        if sql.startswith(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata, started_at, duration_ms, outcome, prompt_tokens, completion_tokens, asked_question_ids, resumed_question_ids"
        ):
            return [
                (
                    "run1",
                    "s1",
                    "scope1",
                    "parent",
                    "main",
                    {"m": "v"},
                    now,
                    12.0,
                    "completed",
                    2,
                    3,
                    ["q-ask"],
                    [],
                )
            ]
        if sql.startswith("SELECT run_id, agent, reads, writes, relations"):
            return [span_row("run1", "a1")]
        if sql.startswith("SELECT id FROM runs WHERE id = ANY"):
            return [("run1",), ("run2",)]
        if sql.startswith("DELETE FROM"):
            return []
        return []

    state.handler = handler
    store = PostgresStore("postgresql://test/db")
    history = asyncio.run(store.artifact_runs("a1", scope="scope1"))
    assert history["total"] == 1
    item = history["items"][0]
    assert item["id"] == "run1"
    roles = {o["role"] for o in item["occurrences"]}
    assert {"event", "read", "write", "relation_source"} <= roles
    # run-level HITL question id included in the SQL match args
    qhistory = asyncio.run(store.artifact_runs("q-ask", scope="scope1"))
    assert qhistory["items"][0]["occurrences"][0]["role"] == "asked_question"
    assert asyncio.run(store.delete_runs(["run1", "run2", "run1"])) == 2


def test_postgres_store_qualifies_tables_with_reactifact_schema_by_default(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    store = PostgresStore("postgresql://test/db")
    asyncio.run(store.export(RunTrace(id="schema-default", outcome="completed")))
    raw = [sql for sql, _ in state.raw_executed]
    assert any('CREATE SCHEMA IF NOT EXISTS "reactifact"' in sql for sql in raw)
    assert any('"reactifact"."runs"' in sql for sql in raw)
    assert any('"reactifact"."spans"' in sql for sql in raw)
    assert not any("CREATE TABLE IF NOT EXISTS runs" in sql for sql in raw)

    custom_state = _State()
    _install_fake_psycopg(monkeypatch, custom_state)
    custom = PostgresStore("postgresql://test/db", schema="trace_custom")
    asyncio.run(custom.export(RunTrace(id="schema-custom", outcome="completed")))
    custom_raw = [sql for sql, _ in custom_state.raw_executed]
    assert any(
        'CREATE SCHEMA IF NOT EXISTS "trace_custom"' in sql for sql in custom_raw
    )
    assert any('"trace_custom"."runs"' in sql for sql in custom_raw)

    legacy_state = _State()
    _install_fake_psycopg(monkeypatch, legacy_state)
    legacy = PostgresStore("postgresql://test/db", schema=None)
    asyncio.run(legacy.export(RunTrace(id="schema-legacy", outcome="completed")))
    legacy_raw = [sql for sql, _ in legacy_state.raw_executed]
    assert not any("CREATE SCHEMA" in sql for sql in legacy_raw)
    assert any("CREATE TABLE IF NOT EXISTS runs" in sql for sql in legacy_raw)


def test_postgres_store_refuses_to_hide_legacy_tables(
    monkeypatch: Any,
) -> None:
    state = _State()

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if sql == "SELECT current_schema()":
            return [("public",)]
        if sql.startswith("SELECT c.relname") and args and args[0] == "public":
            return [("runs",), ("spans",)]
        return []

    state.handler = handler
    _install_fake_psycopg(monkeypatch, state)
    store = PostgresStore("postgresql://test/db")
    with pytest.raises(RuntimeError, match="schema='public'"):
        asyncio.run(store.export(RunTrace(id="legacy-guard", outcome="completed")))
    raw = [sql for sql, _ in state.raw_executed]
    assert not any("CREATE TABLE" in sql for sql in raw)
