"""Postgres KV backend pooling and single-round-trip helpers via a fake driver."""

from __future__ import annotations

import asyncio
import re
import sys
import types
from typing import Any

from reactifact.checkpoints import PostgreSQLKVBackend


class _State:
    def __init__(self) -> None:
        self.handler: Any = lambda sql, args: []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.raw_executed: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.connects = 0
        self.closes = 0


_SCHEMA_TABLE_RE = re.compile(
    r'"[A-Za-z_][A-Za-z0-9_]*"\."(kv_entries|append_entries)"'
)


def _legacy_sql(sql: str) -> str:
    return _SCHEMA_TABLE_RE.sub(r"\1", sql)


def _install_fake_psycopg(monkeypatch: Any, state: _State) -> None:
    class FakeCursor:
        def __init__(self) -> None:
            self.rows: list[tuple[Any, ...]] = []

        async def __aenter__(self) -> FakeCursor:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            state.raw_executed.append((sql, tuple(args)))
            sql = _legacy_sql(sql)
            self.rows = list(state.handler(sql, args))
            state.executed.append((sql, tuple(args)))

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
    psycopg.Error = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)


def test_postgres_kv_pools_connections_and_uses_single_round_trips(
    monkeypatch: Any,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql or "INSERT INTO kv_entries" in sql:
            return []
        if sql.startswith("SELECT data FROM kv_entries"):
            return [('{"v": 0}',)]
        if sql.startswith("INSERT INTO append_entries") and "RETURNING 1" in sql:
            return [(1,)]
        if sql.startswith("SELECT 0, 0::bigint, data"):
            return [(0, 0, '{"v": 0}'), (1, 1, '{"a": 1}')]
        if sql.startswith("SELECT COUNT(*)"):
            return [(2,)]
        return []

    state.handler = handler

    async def scenario() -> None:
        backend = PostgreSQLKVBackend("postgresql://test/db", max_connections=3)
        await backend.set("s", {"v": 0})
        assert await backend.get("s") == {"v": 0}
        assert await backend.append_if_room("s", {"a": 1}, compact_every=None) is True
        assert await backend.append_if_room("s", {"a": 1}, compact_every=5) is True
        snapshot, entries = await backend.load_bundle("s")
        assert snapshot == {"v": 0} and entries == [{"a": 1}]
        # Three calls reused the same pooled connection (schema + reads/writes).
        assert state.connects == 1
        assert state.closes == 0

        sqlite_like = [
            sql
            for sql, _ in state.executed
            if sql.startswith("INSERT INTO append_entries")
        ]
        assert any("FROM kv_entries WHERE key = %s" in sql for sql in sqlite_like)
        assert not any("COUNT(*)" in sql for sql in sqlite_like[:-1])
        assert "COUNT(*)" in sqlite_like[-1]
        assert any(
            "UNION ALL" in sql and "kv_entries" in sql for sql, _ in state.executed
        )
        await backend.aclose()
        assert state.closes == state.connects

    asyncio.run(scenario())


def test_postgres_kv_retries_on_connection_error(monkeypatch: Any) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)
    failed = False

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        nonlocal failed
        if "CREATE" in sql:
            return []
        if sql.startswith("SELECT data FROM kv_entries"):
            if not failed:
                failed = True
                raise RuntimeError("connection lost")
            return [('{"ok": true}',)]
        return []

    state.handler = handler

    async def scenario() -> None:
        backend = PostgreSQLKVBackend("postgresql://test/db", max_connections=2)
        assert await backend.get("k") == {"ok": True}
        assert state.connects == 2  # first connection was discarded and retried
        await backend.aclose()
        assert state.closes == 2

    asyncio.run(scenario())


def test_postgres_kv_uses_reactifact_schema_by_default(monkeypatch: Any) -> None:
    import pytest

    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    def handler(sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if "CREATE" in sql:
            return []
        if sql.startswith("SELECT data FROM kv_entries"):
            return [('{"v": 1}',)]
        if sql == "SELECT current_schema()":
            return [("public",)]
        if sql.startswith("SELECT c.relname") and args and args[0] == "public":
            return [("kv_entries",), ("append_entries",)]
        return []

    state.handler = handler
    backend = PostgreSQLKVBackend("postgresql://test/db")
    with pytest.raises(RuntimeError, match="schema='public'"):
        asyncio.run(backend.get("k"))
    raw = [sql for sql, _ in state.raw_executed]
    assert not any("CREATE TABLE" in sql for sql in raw)

    clean_state = _State()
    _install_fake_psycopg(monkeypatch, clean_state)
    clean_state.handler = lambda sql, args: (
        [('{"v": 1}',)] if sql.startswith("SELECT data FROM kv_entries") else []
    )
    clean = PostgreSQLKVBackend("postgresql://test/db", max_connections=2)
    assert asyncio.run(clean.get("k")) == {"v": 1}
    clean_raw = [sql for sql, _ in clean_state.raw_executed]
    assert any('CREATE SCHEMA IF NOT EXISTS "reactifact"' in sql for sql in clean_raw)
    assert any('"reactifact"."kv_entries"' in sql for sql in clean_raw)

    legacy_state = _State()
    _install_fake_psycopg(monkeypatch, legacy_state)
    legacy_state.handler = lambda sql, args: (
        [('{"v": 1}',)] if sql.startswith("SELECT data FROM kv_entries") else []
    )
    legacy = PostgreSQLKVBackend("postgresql://test/db", schema=None)
    assert asyncio.run(legacy.get("k")) == {"v": 1}
    legacy_raw = [sql for sql, _ in legacy_state.raw_executed]
    assert not any("CREATE SCHEMA" in sql for sql in legacy_raw)
    assert any("CREATE TABLE IF NOT EXISTS kv_entries" in sql for sql in legacy_raw)
