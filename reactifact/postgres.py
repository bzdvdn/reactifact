"""Shared async PostgreSQL connection pool and lifecycle helpers.

PostgreSQL adapters (`PostgresStore`, `PostgreSQLKVBackend`) can either own a
private pool or share one `PostgresPool` across stores, so one bounded set of
connections backs traces, sessions and custom queries. A pool is bound to the
running event loop lazily (asyncio connections are loop-bound); `aclose()`
releases the current loop's idle connections. Passing a shared pool to a store
means that store's `aclose()` leaves the pool open — the owner closes it.

Optional dependency: requires ``pip install "reactifact[pg]"`` (psycopg).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import weakref
from collections.abc import AsyncIterator
from typing import Any


async def _safe_close(raw: Any) -> None:
    close = getattr(raw, "close", None)
    if not callable(close):
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass


class _RawPool:
    """Small asyncio semaphore pool of raw connections for one event loop."""

    def __init__(self, max_connections: int, *, label: str = "PostgresPool") -> None:
        self._sem = asyncio.Semaphore(max(1, int(max_connections)))
        self._idle: list[Any] = []
        self._closed = False
        self._label = label

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def idle_count(self) -> int:
        return len(self._idle)

    async def acquire(self, connect: Any) -> Any:
        await self._sem.acquire()
        if self._closed:
            self._sem.release()
            raise RuntimeError(f"{self._label} is closed")
        while self._idle:
            raw = self._idle.pop()
            if not getattr(raw, "closed", False) and not getattr(raw, "broken", False):
                return raw
        try:
            return await connect()
        except BaseException:
            self._sem.release()
            raise

    async def release(self, raw: Any, *, discard: bool = False) -> None:
        if (
            self._closed
            or discard
            or getattr(raw, "closed", False)
            or getattr(raw, "broken", False)
        ):
            await _safe_close(raw)
        else:
            self._idle.append(raw)
        self._sem.release()

    async def close(self) -> None:
        self._closed = True
        while self._idle:
            await _safe_close(self._idle.pop())


class PostgresLease:
    """One checked-out pooled connection; release it back via `release()`."""

    def __init__(self, raw: Any, pool: _RawPool) -> None:
        self.connection = raw
        self._pool = pool
        self._released = False

    @property
    def released(self) -> bool:
        return self._released

    async def release(self, *, discard: bool = False) -> None:
        if self._released:
            return
        self._released = True
        await self._pool.release(self.connection, discard=discard)


class PostgresPool:
    """Lazily-pooled async PostgreSQL connections, optionally shared by stores.

    `dsn` is a psycopg connection string. Connections are created on demand
    (up to `max_connections` per running event loop) and reused across
    operations. `autocommit` controls the psycopg connection mode (stores that
    commit explicitly use the default `False`; a single-connection adapter that
    relies on autocommit can pass `True` and must not share that pool with
    transactional stores).
    """

    def __init__(
        self,
        dsn: str,
        *,
        max_connections: int = 4,
        autocommit: bool = False,
    ) -> None:
        self.dsn = dsn
        self.max_connections = max(1, int(max_connections))
        self.autocommit = bool(autocommit)
        self._psycopg: Any | None = None
        self._pools: weakref.WeakKeyDictionary[Any, _RawPool] = (
            weakref.WeakKeyDictionary()
        )

    def _driver(self) -> Any:
        if self._psycopg is None:
            from ._extras import require_extra

            self._psycopg = require_extra("PostgresPool", "psycopg", "pg")
        return self._psycopg

    async def _connect(self) -> Any:
        connect = self._driver().AsyncConnection.connect
        if self.autocommit:
            return await connect(self.dsn, autocommit=True)
        return await connect(self.dsn)

    def _pool(self) -> _RawPool:
        loop = asyncio.get_running_loop()
        pool = self._pools.get(loop)
        if pool is None:
            pool = _RawPool(self.max_connections)
            self._pools[loop] = pool
        return pool

    async def acquire(self) -> PostgresLease:
        """Check out one connection; caller must `await lease.release()`."""
        pool = self._pool()
        raw = await pool.acquire(self._connect)
        return PostgresLease(raw, pool)

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        """Borrow one connection; broken connections are discarded on error."""
        lease = await self.acquire()
        discard = False
        try:
            yield lease.connection
        except BaseException:
            discard = True
            raise
        finally:
            await lease.release(discard=discard)

    async def ping(self) -> bool:
        """`SELECT 1` health check over a pooled connection."""
        async with self.connection() as conn:
            cur = await conn.execute("SELECT 1")
            row = await cur.fetchone()
        return bool(row and row[0] == 1)

    async def aclose(self) -> None:
        """Closes pooled connections for the current event loop."""
        pool = self._pools.pop(asyncio.get_running_loop(), None)
        if pool is not None:
            await pool.close()

    async def __aenter__(self) -> PostgresPool:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


__all__ = ["PostgresLease", "PostgresPool"]
