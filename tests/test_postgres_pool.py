"""Shared async PostgresPool unit tests (fake psycopg)."""

from __future__ import annotations

import asyncio
import sys
import types
from typing import Any

import pytest
from reactifact.checkpoints import PostgreSQLKVBackend
from reactifact.postgres import PostgresPool
from reactifact.tracing.postgres import PostgresStore


class _State:
    def __init__(self) -> None:
        self.connects = 0
        self.closes = 0
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.connect_kwargs: list[dict[str, Any]] = []


def _install_fake_psycopg(monkeypatch: pytest.MonkeyPatch, state: _State) -> None:
    class FakeCursor:
        def __init__(self, conn: FakeConnection) -> None:
            self.conn = conn
            self.rows: list[tuple[Any, ...]] = []
            self.rowcount = 0

        async def __aenter__(self) -> FakeCursor:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            state.executed.append((sql, tuple(args)))
            if sql.strip().upper().startswith("SELECT 1"):
                self.rows = [(1,)]
            else:
                self.rows = []

        async def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self.rows)

        async def fetchone(self) -> tuple[Any, ...] | None:
            return self.rows[0] if self.rows else None

    class FakeConnection:
        def __init__(self, dsn: str, autocommit: bool = False) -> None:
            self.dsn = dsn
            self.autocommit = autocommit
            self.closed = False
            self.broken = False

        @classmethod
        async def connect(cls, dsn: str, autocommit: bool = False) -> FakeConnection:
            state.connects += 1
            state.connect_kwargs.append({"autocommit": autocommit})
            return cls(dsn, autocommit)

        def cursor(self) -> FakeCursor:
            return FakeCursor(self)

        async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> FakeCursor:
            cursor = FakeCursor(self)
            await cursor.execute(sql, args)
            return cursor

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

        async def close(self) -> None:
            if not self.closed:
                self.closed = True
                state.closes += 1

    psycopg = types.ModuleType("psycopg")
    psycopg.AsyncConnection = FakeConnection  # type: ignore[attr-defined]
    psycopg.Error = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)


def test_postgres_pool_reuses_connections_pings_and_discards_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    async def scenario() -> None:
        pool = PostgresPool("postgresql://test/db", max_connections=2)
        assert await pool.ping() is True
        async with pool.connection() as first:
            assert first is not None
        async with pool.connection() as second:
            assert second is first
        assert state.connects == 1

        with pytest.raises(RuntimeError, match="boom"):
            async with pool.connection():
                raise RuntimeError("boom")
        # The failed lease was discarded; the next checkout reconnects.
        assert await pool.ping() is True
        assert state.connects == 2
        assert state.closes == 1
        await pool.aclose()
        assert state.closes == 2

    asyncio.run(scenario())


def test_postgres_pool_autocommit_option(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    async def scenario() -> None:
        pool = PostgresPool("postgresql://test/db", autocommit=True)
        async with pool.connection():
            pass
        await pool.aclose()

    asyncio.run(scenario())
    assert state.connect_kwargs == [{"autocommit": True}]


def test_shared_pool_is_not_closed_by_trace_or_kv_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    async def scenario() -> None:
        pool = PostgresPool("postgresql://test/db", max_connections=2)
        store = PostgresStore("postgresql://test/db", pool=pool)
        kv = PostgreSQLKVBackend("postgresql://test/db", pool=pool)
        try:
            await kv.set("s", {"v": 1})
            assert await store.scopes() == []
            assert store.pool is pool and kv.pool is pool
            assert state.connects == 1  # one shared connection served both stores
        finally:
            await store.aclose()
            await kv.aclose()
        # Both stores borrowed the pool: closing them leaves it usable.
        assert state.closes == 0
        assert await pool.ping() is True
        assert state.connects == 1
        await pool.aclose()
        assert state.closes == 1

    asyncio.run(scenario())


def test_owned_pool_is_closed_by_store(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _State()
    _install_fake_psycopg(monkeypatch, state)

    async def scenario() -> None:
        store = PostgresStore("postgresql://test/db")
        kv = PostgreSQLKVBackend("postgresql://test/db")
        await kv.set("s", {"v": 1})
        assert await store.scopes() == []
        await store.aclose()
        await kv.aclose()
        assert state.closes == 2

    asyncio.run(scenario())
