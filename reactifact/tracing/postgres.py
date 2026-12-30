# mypy: ignore-errors
"""PostgreSQL trace sink: pushes `RunTrace` to PG and can serve it back.

Requires the ``pg`` extra (psycopg async): imported lazily, so the `tracing`
package works without it. Schema mirrors the SQLite sink: `runs`/`spans` tables
with reads/writes/relations/llm_calls as jsonb, plus the `tags`/`run_tags`
annotation tables (reviewer labels + notes) — so the dashboard behaves the same
whichever backend it points at.

Both write (`export`) and read (`query`/`get`/annotation methods) are async —
this is what lets the web dashboard in `create_trace_router` read from Postgres
directly.

Connections are pooled per running event loop (`max_connections=` pair, shared
by trace exports and dashboard reads) so many concurrent sessions do not pay a
fresh connect/authenticate round trip for every run or page load. Call
`await store.aclose()` at application shutdown to release the pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import weakref
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from .._pg_schema import (
    DEFAULT_PG_SCHEMA,
    prepare_pg_schema_async,
    qualify_pg_sql,
    validate_pg_schema,
)
from ._shared import (
    SORT_COLUMNS,
    artifact_occurrences,
    as_datetime,
    decisions_from_value,
    like,
    run_insert_values,
    span_from_row,
    span_insert_values,
    string_list,
    tag_assignment_from_row,
)
from .columns import (
    ColumnRun,
    Follow,
    SpanArtifacts,
    TraceColumn,
    extract_columns,
    related_spans_for_run,
    timeline_values_by_run,
)
from .hitl import (
    HITL_COLUMNS,
    decode_hitl_row,
    hitl_patch_for_run,
    hitl_row_for_update,
    merge_hitl_row,
)
from .models import (
    ArtifactRef,
    RelationRef,
    RunTrace,
)
from .quarantine import (
    QUARANTINE_COLUMNS,
    QUARANTINE_DISPOSITIONS,
    decode_quarantine_row,
    merge_quarantine_row,
    quarantine_patch_for_run,
    quarantine_row_for_update,
)
from .retention import RetentionPolicy

_TRACE_TABLES = (
    "runs",
    "spans",
    "tags",
    "run_tags",
    "hitl_questions",
    "quarantine_items",
)
_TRACE_LEGACY_TABLES = ("runs", "spans")


class _PgCursor:
    """Cursor proxy that marks its lease dirty/broken for safe pool reuse."""

    def __init__(self, lease: _PgLease, raw: Any, schema: str | None = None):
        self._lease = lease
        self._raw = raw
        self._schema = schema

    async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> Any:
        self._lease._dirty = True
        qualified = qualify_pg_sql(sql, self._schema, _TRACE_TABLES)
        try:
            return await self._raw.execute(qualified, args)
        except BaseException:
            self._lease._broken = True
            raise

    async def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> Any:
        self._lease._dirty = True
        qualified = qualify_pg_sql(sql, self._schema, _TRACE_TABLES)
        try:
            return await self._raw.executemany(qualified, rows)
        except BaseException:
            self._lease._broken = True
            raise

    async def fetchall(self) -> Any:
        return await self._raw.fetchall()

    async def fetchone(self) -> Any:
        return await self._raw.fetchone()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class _PgLease:
    """One checked-out pool connection; `close()` returns it to the pool."""

    def __init__(self, raw: Any, pool: _PgPool, schema: str | None = None):
        self._raw = raw
        self._pool = pool
        self._schema = schema
        self._dirty = False
        self._broken = False
        self._released = False

    @contextlib.asynccontextmanager
    async def cursor(self) -> AsyncIterator[_PgCursor]:
        try:
            async with self._raw.cursor() as raw:
                yield _PgCursor(self, raw, self._schema)
        except BaseException:
            self._broken = True
            raise

    async def commit(self) -> None:
        await self._raw.commit()
        self._dirty = False

    async def close(self) -> None:
        if self._released:
            return
        self._released = True
        raw = self._raw
        if not self._broken and self._dirty:
            rollback = getattr(raw, "rollback", None)
            if callable(rollback):
                try:
                    result = rollback()
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    self._broken = True
        await self._pool.release(raw, discard=self._broken)


class _PgPool:
    """Small asyncio semaphore connection pool bound to one event loop."""

    def __init__(self, max_connections: int):
        self._sem = asyncio.Semaphore(max(1, int(max_connections)))
        self._idle: list[Any] = []
        self._closed = False

    async def acquire(self, connect: Any) -> Any:
        await self._sem.acquire()
        if self._closed:
            self._sem.release()
            raise RuntimeError("PostgresStore is closed")
        while self._idle:
            raw = self._idle.pop()
            if not getattr(raw, "closed", False):
                return raw
        try:
            return await connect()
        except BaseException:
            self._sem.release()
            raise

    async def release(self, raw: Any, *, discard: bool = False) -> None:
        if self._closed or discard or getattr(raw, "closed", False):
            await self._safe_close(raw)
        else:
            self._idle.append(raw)
        self._sem.release()

    @staticmethod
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

    async def close(self) -> None:
        self._closed = True
        while self._idle:
            await self._safe_close(self._idle.pop())


class PostgresStore:
    """Postgres trace sink with async write + read. Requires the `pg` extra.

    Tables live in the ``reactifact`` PostgreSQL schema by default; pass
    ``schema=`` to override, or ``schema=None`` for legacy unqualified tables
    (the DSN's search_path). The schema is created on demand.
    """

    def __init__(
        self,
        dsn: str,
        *,
        max_runs: int | None = 200,
        column_scan_limit: int | None = 1000,
        max_session_runs: int = 50,
        retention: RetentionPolicy | None = None,
        max_connections: int = 4,
        schema: str | None = DEFAULT_PG_SCHEMA,
    ):
        from .._extras import require_extra

        self._psycopg = require_extra("PostgresStore", "psycopg", "pg")
        self.dsn = dsn
        self.schema = validate_pg_schema(schema)
        self.retention = retention or RetentionPolicy(max_runs=max_runs)
        self.max_runs = self.retention.max_runs
        self.column_scan_limit = column_scan_limit
        self.max_session_runs = max_session_runs
        self.max_connections = max(1, int(max_connections))
        self._pools: weakref.WeakKeyDictionary[Any, _PgPool] = (
            weakref.WeakKeyDictionary()
        )
        self._schema_ready = False
        self._prune_exports = 0

    def _pool(self) -> _PgPool:
        loop = asyncio.get_running_loop()
        pool = self._pools.get(loop)
        if pool is None:
            pool = _PgPool(self.max_connections)
            self._pools[loop] = pool
        return pool

    async def _connect(self) -> _PgLease:
        pool = self._pool()
        raw = await pool.acquire(
            lambda: self._psycopg.AsyncConnection.connect(self.dsn)
        )
        return _PgLease(raw, pool, self.schema)

    async def aclose(self) -> None:
        """Closes pooled connections for the current event loop."""
        pool = self._pools.pop(asyncio.get_running_loop(), None)
        if pool is not None:
            await pool.close()

    async def __aenter__(self) -> PostgresStore:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        lock = getattr(self, "_schema_locks", None)
        if lock is None:
            lock = weakref.WeakKeyDictionary()
            self._schema_locks = lock
        loop = asyncio.get_running_loop()
        loop_lock = lock.setdefault(loop, asyncio.Lock())
        async with loop_lock:
            if self._schema_ready:
                return
            await self._create_schema()

    async def _create_schema(self) -> None:
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await prepare_pg_schema_async(
                    cur,
                    schema=self.schema,
                    tables=_TRACE_TABLES,
                    legacy_tables=_TRACE_LEGACY_TABLES,
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS runs (
                        id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL DEFAULT '',
                        scope TEXT NOT NULL DEFAULT '',
                        parent_run_id TEXT NOT NULL DEFAULT '',
                        branch TEXT NOT NULL DEFAULT '',
                        metadata JSONB NOT NULL DEFAULT '{}',
                        started_at TIMESTAMPTZ NOT NULL,
                        duration_ms REAL NOT NULL,
                        outcome TEXT NOT NULL,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        truncated INTEGER NOT NULL DEFAULT 0,
                        decisions JSONB NOT NULL DEFAULT '[]',
                        invocation_id TEXT NOT NULL DEFAULT '',
                        invocation_scope TEXT NOT NULL DEFAULT '',
                        idempotency_key TEXT NOT NULL DEFAULT '',
                        resumed_question_id TEXT NOT NULL DEFAULT '',
                        asked_question_ids JSONB NOT NULL DEFAULT '[]',
                        resumed_question_ids JSONB NOT NULL DEFAULT '[]',
                        llm_calls_count INTEGER NOT NULL DEFAULT 0,
                        tool_calls_count INTEGER NOT NULL DEFAULT 0,
                        error_count INTEGER NOT NULL DEFAULT 0,
                        max_span_ms REAL NOT NULL DEFAULT 0
                    )
                    """
                )
                await cur.execute(
                    """
                    ALTER TABLE runs ADD COLUMN IF NOT EXISTS parent_run_id TEXT NOT NULL DEFAULT ''
                    """
                )
                await cur.execute(
                    """
                    ALTER TABLE runs ADD COLUMN IF NOT EXISTS branch TEXT NOT NULL DEFAULT ''
                    """
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS spans (
                        id BIGSERIAL PRIMARY KEY,
                        run_id TEXT NOT NULL REFERENCES runs(id),
                        agent TEXT NOT NULL,
                        event_type TEXT NOT NULL DEFAULT '',
                        event_artifact_type TEXT NOT NULL DEFAULT '',
                        latency_ms REAL NOT NULL DEFAULT 0,
                        error TEXT,
                        started_at TIMESTAMPTZ,
                        reads JSONB NOT NULL DEFAULT '[]',
                        writes JSONB NOT NULL DEFAULT '[]',
                        relations JSONB NOT NULL DEFAULT '[]',
                        llm_calls JSONB NOT NULL DEFAULT '[]',
                        produces JSONB NOT NULL DEFAULT '[]',
                        tools JSONB NOT NULL DEFAULT '[]',
                        event_artifact_id TEXT NOT NULL DEFAULT '',
                        contract JSONB NOT NULL DEFAULT '{}',
                        operations JSONB NOT NULL DEFAULT '[]',
                        stage TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tags (
                        name TEXT PRIMARY KEY,
                        color TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS run_tags (
                        run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                        tag TEXT NOT NULL REFERENCES tags(name) ON DELETE CASCADE,
                        note TEXT NOT NULL DEFAULT '',
                        created_at TIMESTAMPTZ NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL,
                        PRIMARY KEY (run_id, tag)
                    )
                    """
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS hitl_questions (
                        scope TEXT NOT NULL DEFAULT '',
                        session_id TEXT NOT NULL DEFAULT '',
                        question_id TEXT NOT NULL,
                        kind TEXT NOT NULL DEFAULT '',
                        question TEXT NOT NULL DEFAULT '',
                        notes JSONB NOT NULL DEFAULT '{}',
                        resolution_schema JSONB NOT NULL DEFAULT '{}',
                        answered INTEGER NOT NULL DEFAULT 0,
                        asked_in_run_id TEXT NOT NULL DEFAULT '',
                        asked_agent TEXT NOT NULL DEFAULT '',
                        asked_outcome TEXT NOT NULL DEFAULT '',
                        asked_at TEXT NOT NULL DEFAULT '',
                        answered_in_run_id TEXT NOT NULL DEFAULT '',
                        answered_run_ids JSONB NOT NULL DEFAULT '[]',
                        answered_outcome TEXT NOT NULL DEFAULT '',
                        answered_at TEXT NOT NULL DEFAULT '',
                        answer_artifact_id TEXT NOT NULL DEFAULT '',
                        resolution TEXT,
                        resolution_data JSONB NOT NULL DEFAULT '{}',
                        resolved_at TEXT,
                        wait_ms REAL,
                        expires_at TEXT NOT NULL DEFAULT '',
                        requested_by TEXT NOT NULL DEFAULT '',
                        requested_channel TEXT NOT NULL DEFAULT '',
                        answered_by TEXT NOT NULL DEFAULT '',
                        answer_channel TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (scope, session_id, question_id)
                    )
                    """
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_hitl_asked "
                    "ON hitl_questions(asked_at DESC)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_hitl_session "
                    "ON hitl_questions(session_id)"
                )
                await cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS quarantine_items (
                        scope TEXT NOT NULL DEFAULT '',
                        session_id TEXT NOT NULL DEFAULT '',
                        marker_id TEXT NOT NULL,
                        expectation_id TEXT NOT NULL DEFAULT '',
                        artifact_id TEXT NOT NULL DEFAULT '',
                        artifact_type TEXT NOT NULL DEFAULT '',
                        artifact_type_id TEXT NOT NULL DEFAULT '',
                        artifact_version INTEGER NOT NULL DEFAULT 0,
                        reason TEXT NOT NULL DEFAULT '',
                        owner TEXT NOT NULL DEFAULT '',
                        manifest_sha256 TEXT NOT NULL DEFAULT '',
                        propagated_from TEXT NOT NULL DEFAULT '',
                        aggregate TEXT NOT NULL DEFAULT '',
                        asked_in_run_id TEXT NOT NULL DEFAULT '',
                        asked_agent TEXT NOT NULL DEFAULT '',
                        asked_at TEXT NOT NULL DEFAULT '',
                        disposition TEXT NOT NULL DEFAULT '',
                        disposition_actor TEXT NOT NULL DEFAULT '',
                        disposition_reason TEXT NOT NULL DEFAULT '',
                        disposition_note TEXT NOT NULL DEFAULT '',
                        disposed_at TEXT NOT NULL DEFAULT '',
                        updated_at TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (scope, session_id, marker_id)
                    )
                    """
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_quarantine_status "
                    "ON quarantine_items(disposition, asked_at DESC)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_quarantine_owner "
                    "ON quarantine_items(owner)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_quarantine_session "
                    "ON quarantine_items(session_id)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_spans_run ON spans(run_id)",
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_run_tags_tag ON run_tags(tag)",
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_run_tags_run ON run_tags(run_id)",
                )
                # Old databases predate the token/scope columns.
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "scope TEXT NOT NULL DEFAULT ''"
                )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "metadata JSONB NOT NULL DEFAULT '{}'"
                )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "prompt_tokens INTEGER NOT NULL DEFAULT 0"
                )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "completion_tokens INTEGER NOT NULL DEFAULT 0"
                )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "truncated INTEGER NOT NULL DEFAULT 0"
                )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "decisions JSONB NOT NULL DEFAULT '[]'"
                )
                for column in (
                    "invocation_id",
                    "invocation_scope",
                    "idempotency_key",
                ):
                    await cur.execute(
                        "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                        f"{column} TEXT NOT NULL DEFAULT ''"
                    )
                await cur.execute(
                    "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                    "resumed_question_id TEXT NOT NULL DEFAULT ''"
                )
                for column in ("asked_question_ids", "resumed_question_ids"):
                    await cur.execute(
                        "ALTER TABLE runs ADD COLUMN IF NOT EXISTS "
                        f"{column} JSONB NOT NULL DEFAULT '[]'"
                    )
                for ddl in (
                    "llm_calls_count INTEGER NOT NULL DEFAULT 0",
                    "tool_calls_count INTEGER NOT NULL DEFAULT 0",
                    "error_count INTEGER NOT NULL DEFAULT 0",
                    "max_span_ms REAL NOT NULL DEFAULT 0",
                ):
                    await cur.execute(
                        f"ALTER TABLE runs ADD COLUMN IF NOT EXISTS {ddl}"
                    )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "produces JSONB NOT NULL DEFAULT '[]'"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "event_artifact_type TEXT NOT NULL DEFAULT ''"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "tools JSONB NOT NULL DEFAULT '[]'"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "event_artifact_id TEXT NOT NULL DEFAULT ''"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "contract JSONB NOT NULL DEFAULT '{}'"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "operations JSONB NOT NULL DEFAULT '[]'"
                )
                await cur.execute(
                    "ALTER TABLE spans ADD COLUMN IF NOT EXISTS "
                    "stage TEXT NOT NULL DEFAULT ''"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_runs_scope_started "
                    "ON runs(scope, started_at DESC)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_runs_started "
                    "ON runs(started_at DESC, id DESC)"
                )
                await cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_runs_scope_started_id "
                    "ON runs(scope, started_at DESC, id DESC)"
                )
            await conn.commit()
        finally:
            await conn.close()
        self._schema_ready = True

    async def export(self, trace: RunTrace) -> None:
        await self.export_many([trace])

    async def export_many(self, traces: Sequence[RunTrace]) -> None:
        """Commit a batch of finished traces in one Postgres transaction.

        Runs and spans are inserted with one `executemany` each for the batch;
        retention is checked once for the batch. A failing batch is rolled
        back by the connection; the Tracer falls back to per-trace export.
        """
        items = list(traces)
        if not items:
            return

        import psycopg.types.json  # pyright: ignore[reportMissingImports]

        jsonify = lambda value: psycopg.types.json.Jsonb(value)  # noqa: E731
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                run_sql = (
                    "INSERT INTO runs (id, session_id, scope, parent_run_id, branch, "
                    "metadata, started_at, duration_ms, outcome, prompt_tokens, "
                    "completion_tokens, truncated, decisions, invocation_id, "
                    "invocation_scope, idempotency_key, resumed_question_id, "
                    "asked_question_ids, resumed_question_ids, llm_calls_count, "
                    "tool_calls_count, error_count, max_span_ms) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                )
                await self._execute_many_cur(
                    cur,
                    run_sql,
                    [
                        run_insert_values(
                            trace,
                            timestamp=lambda moment: moment,
                            jsonify=jsonify,
                        )
                        for trace in items
                    ],
                )
                span_sql = (
                    "INSERT INTO spans (run_id, agent, event_type, "
                    "event_artifact_type, latency_ms, error, started_at, reads, "
                    "writes, relations, llm_calls, produces, tools, "
                    "event_artifact_id, contract, operations, stage) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "%s, %s, %s, %s, %s)"
                )
                await self._execute_many_cur(
                    cur,
                    span_sql,
                    [
                        span_insert_values(
                            trace.id,
                            span,
                            timestamp=lambda moment: moment,
                            jsonify=jsonify,
                        )
                        for trace in items
                        for span in trace.spans
                    ],
                )
                for trace in items:
                    for patch in hitl_patch_for_run(trace):
                        await self._apply_hitl_cur(cur, patch, jsonify=jsonify)
                    for patch in quarantine_patch_for_run(trace):
                        await self._apply_quarantine_cur(cur, patch)
                if self._prune_due():
                    await self._prune_cur(cur)
            await conn.commit()
        finally:
            await conn.close()

    @staticmethod
    async def _execute_many_cur(
        cur: Any, sql: str, rows: list[tuple[Any, ...]]
    ) -> None:
        if not rows:
            return
        executemany = getattr(cur, "executemany", None)
        if callable(executemany):
            await executemany(sql, rows)
        else:
            for params in rows:
                await cur.execute(sql, params)

    async def _apply_hitl_cur(
        self,
        cur: Any,
        patch: dict[str, Any],
        *,
        jsonify: Any,
    ) -> None:
        scope = str(patch.get("scope") or "")
        session_id = str(patch.get("session_id") or "")
        qid = str(patch.get("question_id") or "")
        if not qid:
            return
        await cur.execute(
            "SELECT "
            + ", ".join(HITL_COLUMNS)
            + " FROM hitl_questions WHERE scope = %s AND session_id = %s "
            "AND question_id = %s",
            (scope, session_id, qid),
        )
        existing_row = await cur.fetchone()
        existing = (
            dict(zip(HITL_COLUMNS, existing_row, strict=False))
            if existing_row is not None
            else None
        )
        merged = merge_hitl_row(existing, patch)
        if merged is None:
            return
        values = hitl_row_for_update(merged)
        for key in ("notes", "resolution_schema", "resolution_data"):
            values[key] = jsonify(values[key])
        values["answered_run_ids"] = jsonify(values["answered_run_ids"])
        if existing is None:
            placeholders = ", ".join("%s" for _ in HITL_COLUMNS)
            await cur.execute(
                f"INSERT INTO hitl_questions ({', '.join(HITL_COLUMNS)}) "
                f"VALUES ({placeholders})",
                tuple(values[column] for column in HITL_COLUMNS),
            )
        else:
            updates = [
                column
                for column in HITL_COLUMNS
                if column not in ("scope", "session_id", "question_id")
            ]
            await cur.execute(
                "UPDATE hitl_questions SET "
                + ", ".join(f"{column} = %s" for column in updates)
                + " WHERE scope = %s AND session_id = %s AND question_id = %s",
                (
                    *(values[column] for column in updates),
                    scope,
                    session_id,
                    qid,
                ),
            )

    async def _apply_quarantine_cur(
        self,
        cur: Any,
        patch: dict[str, Any],
    ) -> None:
        scope = str(patch.get("scope") or "")
        session_id = str(patch.get("session_id") or "")
        marker_id = str(patch.get("marker_id") or "")
        if not marker_id:
            return
        await cur.execute(
            "SELECT "
            + ", ".join(QUARANTINE_COLUMNS)
            + " FROM quarantine_items WHERE scope = %s AND session_id = %s "
            "AND marker_id = %s",
            (scope, session_id, marker_id),
        )
        existing_row = await cur.fetchone()
        existing = (
            dict(zip(QUARANTINE_COLUMNS, existing_row, strict=False))
            if existing_row is not None
            else None
        )
        merged = merge_quarantine_row(existing, patch)
        if merged is None:
            return
        values = quarantine_row_for_update(merged)
        if existing is None:
            placeholders = ", ".join("%s" for _ in QUARANTINE_COLUMNS)
            await cur.execute(
                f"INSERT INTO quarantine_items ({', '.join(QUARANTINE_COLUMNS)}) "
                f"VALUES ({placeholders})",
                tuple(values[column] for column in QUARANTINE_COLUMNS),
            )
        else:
            updates = [
                column
                for column in QUARANTINE_COLUMNS
                if column not in ("scope", "session_id", "marker_id")
            ]
            await cur.execute(
                "UPDATE quarantine_items SET "
                + ", ".join(f"{column} = %s" for column in updates)
                + " WHERE scope = %s AND session_id = %s AND marker_id = %s",
                (
                    *(values[column] for column in updates),
                    scope,
                    session_id,
                    marker_id,
                ),
            )

    def _prune_due(self) -> bool:
        """Amortizes automatic retention during exports (see TraceStore)."""
        policy = self.retention
        if policy.max_runs is None and policy.max_age_days is None:
            self._prune_exports = 0
            return False
        self._prune_exports += 1
        if policy.max_runs is not None and policy.max_runs <= 16:
            every = 1
        elif policy.max_runs is not None:
            every = min(64, max(1, policy.max_runs // 4))
        else:
            every = 32
        if self._prune_exports >= every:
            self._prune_exports = 0
            return True
        return False

    @staticmethod
    def _unprotected_stale_sql(
        policy: RetentionPolicy, scope: str | None
    ) -> tuple[str, list[Any]]:
        parts: list[str] = []
        args: list[Any] = []
        if policy.max_runs is not None:
            inner = " WHERE scope = %s" if scope is not None else ""
            parts.append(
                "id IN (SELECT id FROM runs"
                + inner
                + " ORDER BY started_at DESC, id DESC OFFSET %s)"
            )
            if scope is not None:
                args.append(scope)
            args.append(policy.max_runs)
        cutoff = policy.cutoff()
        if cutoff is not None:
            condition = "started_at < %s"
            if scope is not None:
                condition += " AND scope = %s"
            parts.append(condition)
            args.append(cutoff)
            if scope is not None:
                args.append(scope)
        return " OR ".join(f"({part})" for part in parts), args

    async def _prune_cur(
        self,
        cur: Any,
        keep: int | None = None,
        *,
        scope: str | None = None,
        dry_run: bool = False,
    ) -> int:
        policy = self.retention
        if keep is not None:
            policy = RetentionPolicy(
                max_runs=keep,
                max_age_days=policy.max_age_days,
                keep_failed=policy.keep_failed,
                keep_tags=policy.keep_tags,
            )
        if policy.max_runs is None and policy.max_age_days is None:
            return 0
        if not policy.keep_failed and not policy.keep_tags:
            cond, cond_args = self._unprotected_stale_sql(policy, scope)
            await cur.execute(
                f"SELECT COUNT(*) FROM runs WHERE {cond}", tuple(cond_args)
            )
            row = await cur.fetchone()
            count = int(row[0] or 0) if row is not None else 0
            if dry_run or not count:
                return count
            await cur.execute(
                f"DELETE FROM spans WHERE run_id IN (SELECT id FROM runs WHERE {cond})",
                tuple(cond_args),
            )
            await cur.execute(
                f"DELETE FROM run_tags WHERE run_id IN "
                f"(SELECT id FROM runs WHERE {cond})",
                tuple(cond_args),
            )
            await cur.execute(f"DELETE FROM runs WHERE {cond}", tuple(cond_args))
            return count
        where = " WHERE scope = %s" if scope is not None else ""
        args: tuple[Any, ...] = (scope,) if scope is not None else ()
        await cur.execute(
            f"SELECT id, outcome, started_at FROM runs{where} "
            "ORDER BY started_at DESC, id DESC",
            args,
        )
        rows = await cur.fetchall()
        await cur.execute("SELECT run_id, tag FROM run_tags")
        tags: dict[str, set[str]] = {}
        for run_id, tag in await cur.fetchall():
            tags.setdefault(run_id, set()).add(tag)
        cutoff = policy.cutoff()
        unprotected = [
            (run_id, outcome, started)
            for run_id, outcome, started in rows
            if not policy.protects(outcome=outcome, tags=tags.get(run_id, set()))
        ]
        keep_ids = (
            {run_id for run_id, _, _ in unprotected[: policy.max_runs]}
            if policy.max_runs is not None
            else set()
        )
        ids = [
            run_id
            for run_id, _outcome, started in unprotected
            if (policy.max_runs is not None and run_id not in keep_ids)
            or (cutoff is not None and started < cutoff)
        ]
        if dry_run or not ids:
            return len(ids)
        placeholders = ",".join("%s" for _ in ids)
        await cur.execute(
            f"DELETE FROM spans WHERE run_id IN ({placeholders})", tuple(ids)
        )
        await cur.execute(
            f"DELETE FROM run_tags WHERE run_id IN ({placeholders})", tuple(ids)
        )
        await cur.execute(f"DELETE FROM runs WHERE id IN ({placeholders})", tuple(ids))
        return len(ids)

    async def prune(
        self,
        keep: int | None = None,
        *,
        scope: str | None = None,
        dry_run: bool = False,
    ) -> int:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                removed = await self._prune_cur(cur, keep, scope=scope, dry_run=dry_run)
            await conn.commit()
        finally:
            await conn.close()
        return removed

    async def scopes(self) -> list[str]:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT DISTINCT scope FROM runs WHERE scope != '' ORDER BY scope"
                )
                return [str(row[0]) for row in await cur.fetchall()]
        finally:
            await conn.close()

    async def scope_stats(self) -> list[dict[str, Any]]:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT scope, COUNT(*), "
                    "SUM(CASE WHEN outcome != 'completed' THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(prompt_tokens), 0), "
                    "COALESCE(SUM(completion_tokens), 0), "
                    "COALESCE(SUM(duration_ms), 0), MAX(started_at) "
                    "FROM runs GROUP BY scope ORDER BY MAX(started_at) DESC"
                )
                return [
                    {
                        "scope": str(row[0]),
                        "runs": int(row[1]),
                        "errors": int(row[2] or 0),
                        "prompt_tokens": int(row[3]),
                        "completion_tokens": int(row[4]),
                        "duration_ms": round(float(row[5]), 1),
                        "last_started_at": row[6],
                    }
                    for row in await cur.fetchall()
                ]
        finally:
            await conn.close()

    async def delete_run(self, trace_id: str) -> bool:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT 1 FROM runs WHERE id = %s", (trace_id,))
                if await cur.fetchone() is None:
                    return False
                await cur.execute("DELETE FROM spans WHERE run_id = %s", (trace_id,))
                await cur.execute("DELETE FROM run_tags WHERE run_id = %s", (trace_id,))
                await cur.execute("DELETE FROM runs WHERE id = %s", (trace_id,))
            await conn.commit()
        finally:
            await conn.close()
        return True

    async def delete_runs(self, run_ids: list[str]) -> int:
        ids = list(dict.fromkeys(str(item) for item in run_ids if item))
        if not ids:
            return 0
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT id FROM runs WHERE id = ANY(%s)", (ids,))
                existing = [r[0] for r in await cur.fetchall()]
                if not existing:
                    return 0
                await cur.execute(
                    "DELETE FROM spans WHERE run_id = ANY(%s)", (existing,)
                )
                await cur.execute(
                    "DELETE FROM run_tags WHERE run_id = ANY(%s)", (existing,)
                )
                await cur.execute("DELETE FROM runs WHERE id = ANY(%s)", (existing,))
            await conn.commit()
        finally:
            await conn.close()
        return len(existing)

    async def delete_session(self, session_id: str) -> int:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id FROM runs WHERE session_id = %s", (session_id,)
                )
                ids = [r[0] for r in await cur.fetchall()]
                if not ids:
                    return 0
                placeholders = ",".join("%s" for _ in ids)
                await cur.execute(
                    f"DELETE FROM spans WHERE run_id IN ({placeholders})", tuple(ids)
                )
                await cur.execute(
                    f"DELETE FROM run_tags WHERE run_id IN ({placeholders})", tuple(ids)
                )
                await cur.execute(
                    f"DELETE FROM runs WHERE id IN ({placeholders})", tuple(ids)
                )
                await cur.execute(
                    "DELETE FROM hitl_questions WHERE session_id = %s",
                    (session_id,),
                )
                await cur.execute(
                    "DELETE FROM quarantine_items WHERE session_id = %s",
                    (session_id,),
                )
            await conn.commit()
        finally:
            await conn.close()
        return len(ids)

    def _where(
        self,
        session_id: str | None,
        scope: str | None,
        outcome: str | None,
        branch: str | None,
        parent_run_id: str | None,
        tags: list[str] | None,
        tag_mode: str,
        q: str | None,
        agent: str | None = None,
        has_errors: bool | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        min_tokens: int | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        if session_id is not None:
            where.append("session_id = %s")
            args.append(session_id)
        if scope is not None:
            where.append("scope = %s")
            args.append(scope)
        if outcome is not None:
            where.append("outcome = %s")
            args.append(outcome)
        if branch is not None:
            where.append("branch = %s")
            args.append(branch)
        if parent_run_id is not None:
            where.append("parent_run_id = %s")
            args.append(parent_run_id)
        if tags:
            placeholders = ",".join("%s" for _ in tags)
            if tag_mode == "all":
                where.append(
                    "(SELECT COUNT(*) FROM run_tags rt WHERE rt.run_id = runs.id "
                    f"AND rt.tag IN ({placeholders})) = %s"
                )
                args.extend(tags)
                args.append(len(tags))
            else:
                where.append(
                    "EXISTS (SELECT 1 FROM run_tags rt WHERE rt.run_id = runs.id "
                    f"AND rt.tag IN ({placeholders}))"
                )
                args.extend(tags)
        if q:
            pattern = like(q)
            where.append(
                "(runs.id LIKE %s ESCAPE '!' OR runs.session_id LIKE %s ESCAPE '!' "
                "OR runs.outcome LIKE %s ESCAPE '!' "
                "OR EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id "
                "AND (s.agent LIKE %s ESCAPE '!' OR s.error LIKE %s ESCAPE '!')))"
            )
            args.extend([pattern, pattern, pattern, pattern, pattern])
        if agent is not None:
            where.append(
                "EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id "
                "AND s.agent = %s)"
            )
            args.append(agent)
        if has_errors is not None:
            error_clause = (
                "(error_count > 0 OR (outcome != 'completed' AND outcome != ''))"
            )
            where.append(error_clause if has_errors else f"NOT {error_clause}")
        if min_duration_ms is not None:
            where.append("duration_ms >= %s")
            args.append(min_duration_ms)
        if max_duration_ms is not None:
            where.append("duration_ms <= %s")
            args.append(max_duration_ms)
        if min_tokens is not None:
            where.append("(prompt_tokens + completion_tokens) >= %s")
            args.append(min_tokens)
        if max_tokens is not None:
            where.append("(prompt_tokens + completion_tokens) <= %s")
            args.append(max_tokens)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        return where_sql, args

    @staticmethod
    def _resumed_ids(resumed: list[str], compat: str = "") -> tuple[str, ...]:
        values = list(resumed)
        if compat and compat not in values:
            values.append(compat)
        return tuple(values)

    async def _spans_by_run_cur(
        self,
        cur: Any,
        run_ids: Sequence[str],
        limit: int | None,
    ) -> dict[str, list[SpanArtifacts]]:
        """Per-run span artifacts in one query (optionally capped per run)."""
        ids = list(dict.fromkeys(run_ids))
        if not ids:
            return {}
        cols = (
            "run_id, agent, reads, writes, event_artifact_id, "
            "event_artifact_type, relations"
        )
        if limit is None:
            sql = f"SELECT {cols} FROM spans WHERE run_id = ANY(%s) ORDER BY run_id, id"
            args: tuple[Any, ...] = (ids,)
        else:
            sql = (
                f"SELECT {cols} FROM ("
                f"SELECT {cols}, "
                "ROW_NUMBER() OVER (PARTITION BY run_id ORDER BY id) AS rn "
                "FROM spans WHERE run_id = ANY(%s)"
                ") ranked WHERE rn <= %s ORDER BY run_id, rn"
            )
            args = (ids, limit)
        await cur.execute(sql, args)
        out: dict[str, list[SpanArtifacts]] = {}
        for (
            rid,
            agent,
            reads,
            writes,
            event_artifact_id,
            event_artifact_type,
            relations,
        ) in await cur.fetchall():
            out.setdefault(rid, []).append(
                SpanArtifacts(
                    agent=agent,
                    reads=[ArtifactRef(**d) for d in reads],
                    writes=[ArtifactRef(**d) for d in writes],
                    event_artifact_id=str(event_artifact_id or ""),
                    event_artifact_type=str(event_artifact_type or ""),
                    relations=[RelationRef(**d) for d in (relations or [])],
                )
            )
        return out

    @staticmethod
    def _column_run(row: Sequence[Any]) -> ColumnRun:
        return ColumnRun(
            id=row[0],
            session_id=row[1],
            started_at=as_datetime(row[2]) or datetime(1970, 1, 1, tzinfo=UTC),
            outcome=str(row[3] or ""),
            asked_question_ids=tuple(string_list(row[4])),
            resumed_question_ids=tuple(
                PostgresStore._resumed_ids(string_list(row[5]), str(row[6] or ""))
            ),
        )

    async def query(
        self,
        *,
        session_id: str | None = None,
        scope: str | None = None,
        outcome: str | None = None,
        branch: str | None = None,
        parent_run_id: str | None = None,
        tags: list[str] | None = None,
        tag_mode: str = "any",
        q: str | None = None,
        agent: str | None = None,
        has_errors: bool | None = None,
        min_duration_ms: float | None = None,
        max_duration_ms: float | None = None,
        min_tokens: int | None = None,
        max_tokens: int | None = None,
        sort: str = "started_at",
        order: str = "desc",
        columns: Sequence[TraceColumn] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        await self._ensure_schema()
        where_sql, args = self._where(
            session_id,
            scope,
            outcome,
            branch,
            parent_run_id,
            tags,
            tag_mode,
            q,
            agent,
            has_errors,
            min_duration_ms,
            max_duration_ms,
            min_tokens,
            max_tokens,
        )
        sort_col = SORT_COLUMNS.get(sort, "started_at")
        direction = "ASC" if order.lower() == "asc" else "DESC"

        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"SELECT COUNT(*), COALESCE(SUM(duration_ms), 0), "
                    f"COALESCE(SUM(prompt_tokens), 0), "
                    f"COALESCE(SUM(completion_tokens), 0), "
                    f"COALESCE(SUM(CASE WHEN error_count > 0 OR "
                    f"(outcome != 'completed' AND outcome != '') THEN 1 ELSE 0 END), 0), "
                    f"COALESCE(SUM(llm_calls_count), 0), "
                    f"COALESCE(SUM(tool_calls_count), 0) "
                    f"FROM runs{where_sql}",
                    tuple(args),
                )
                totals = await cur.fetchone()
                total = totals[0]
                stats = {
                    "runs": totals[0],
                    "duration_ms": round(totals[1], 1),
                    "prompt_tokens": totals[2],
                    "completion_tokens": totals[3],
                    "errors": totals[4],
                    "llm_calls": totals[5],
                    "tool_calls": totals[6],
                }
                await cur.execute(
                    f"SELECT id, session_id, scope, parent_run_id, branch, "
                    f"metadata, started_at, duration_ms, outcome, prompt_tokens, "
                    f"completion_tokens, "
                    f"(SELECT COUNT(*) FROM spans WHERE run_id = runs.id) AS spans_count, "
                    f"resumed_question_id, asked_question_ids, resumed_question_ids, "
                    f"llm_calls_count, tool_calls_count, error_count, max_span_ms "
                    f"FROM runs{where_sql} ORDER BY {sort_col} {direction} "
                    f"LIMIT %s OFFSET %s",
                    (*args, limit, offset),
                )
                rows = await cur.fetchall()
                run_ids = [r[0] for r in rows]
                tags_by_run: dict[str, list[dict[str, Any]]] = {}
                if run_ids:
                    placeholders = ",".join("%s" for _ in run_ids)
                    await cur.execute(
                        "SELECT rt.run_id, rt.tag, rt.note, COALESCE(t.color, '') "
                        "FROM run_tags rt LEFT JOIN tags t ON t.name = rt.tag "
                        f"WHERE rt.run_id IN ({placeholders}) ORDER BY rt.created_at",
                        tuple(run_ids),
                    )
                    for run_id, tag, note, color in await cur.fetchall():
                        tags_by_run.setdefault(run_id, []).append(
                            {"tag": tag, "note": note, "color": color}
                        )
                fields_by_run: dict[str, dict[str, str]] = {}
                if run_ids and columns:
                    spans_by_run = await self._spans_by_run_cur(
                        cur, run_ids, self.column_scan_limit
                    )
                    needs_session = any(c.scope == "session" for c in columns)
                    follows: set[Follow] = {
                        c.effective_follow() or "resumed_question"
                        for c in columns
                        if c.scope == "related_run"
                    }
                    needs_related = bool(follows)
                    needs_timeline = any(c.source == "timeline" for c in columns)
                    session_data: dict[
                        str, list[tuple[ColumnRun, list[SpanArtifacts]]]
                    ] = {}
                    if needs_session or needs_related or needs_timeline:
                        sessions = sorted({r[1] for r in rows if r[1]})
                        if sessions:
                            await cur.execute(
                                "SELECT id, session_id, started_at, outcome, "
                                "asked_question_ids, resumed_question_ids, "
                                "resumed_question_id FROM runs "
                                "WHERE session_id = ANY(%s) "
                                "ORDER BY session_id ASC, started_at ASC, id ASC",
                                (sessions,),
                            )
                            grouped: dict[str, list[ColumnRun]] = {}
                            for meta_row in await cur.fetchall():
                                meta = self._column_run(meta_row)
                                grouped.setdefault(meta.session_id, []).append(meta)
                            capped: dict[str, list[ColumnRun]] = {}
                            all_session_runs: list[str] = []
                            for sid in sessions:
                                ordered = grouped.get(sid, [])
                                if not ordered:
                                    continue
                                if len(ordered) > self.max_session_runs:
                                    half = max(1, self.max_session_runs // 2)
                                    ordered = ordered[:half] + ordered[-half:]
                                capped[sid] = ordered
                                all_session_runs.extend(meta.id for meta in ordered)
                            by_run = await self._spans_by_run_cur(
                                cur, all_session_runs, self.column_scan_limit
                            )
                            session_data = {
                                sid: [
                                    (meta, by_run.get(meta.id, [])) for meta in ordered
                                ]
                                for sid, ordered in capped.items()
                            }
                    timeline_cache: dict[str, dict[str, dict[str, str | None]]] = {}
                    if needs_timeline:
                        for sid, entries in session_data.items():
                            if not entries:
                                continue
                            runs = [meta for meta, _ in entries]
                            by_run = {meta.id: spans for meta, spans in entries}
                            timeline_cache[sid] = timeline_values_by_run(runs, by_run)
                    for row in rows:
                        sid = row[1]
                        entries = session_data.get(sid, [])
                        session_spans: list[SpanArtifacts] | None = None
                        if needs_session and entries:
                            session_spans = []
                            for meta, spans in entries:
                                session_spans.extend(spans)
                                if meta.id == row[0]:
                                    break
                        related_spans: dict[str, list[SpanArtifacts] | None] | None = (
                            None
                        )
                        if needs_related and entries:
                            runs = [meta for meta, _ in entries]
                            by_run = {meta.id: spans for meta, spans in entries}
                            related_spans = {
                                follow: related_spans_for_run(
                                    row[0], runs, by_run, follow=follow
                                )
                                for follow in follows
                            }
                        timeline_values = (
                            timeline_cache.get(sid, {}).get(row[0])
                            if needs_timeline
                            else None
                        )
                        fields_by_run[row[0]] = extract_columns(
                            spans_by_run.get(row[0], []),
                            columns,
                            session_spans=session_spans,
                            related_spans=related_spans,
                            timeline_values=timeline_values,
                        )
        finally:
            await conn.close()

        items = [
            {
                "id": r[0],
                "session_id": r[1],
                "scope": r[2],
                "parent_run_id": r[3],
                "branch": r[4],
                "metadata": r[5] or {},
                "started_at": r[6],
                "duration_ms": round(r[7], 1),
                "outcome": r[8],
                "prompt_tokens": r[9],
                "completion_tokens": r[10],
                "spans": r[11],
                "resumed_question_id": str(r[12] or "") if len(r) > 12 else "",
                "asked_question_ids": (string_list(r[13]) if len(r) > 13 else []),
                "resumed_question_ids": (string_list(r[14]) if len(r) > 14 else []),
                "llm_calls": r[15] if len(r) > 15 else 0,
                "tool_calls": r[16] if len(r) > 16 else 0,
                "error_count": r[17] if len(r) > 17 else 0,
                "max_span_ms": round(r[18], 1) if len(r) > 18 else 0.0,
                "tags": tags_by_run.get(r[0], []),
                "fields": fields_by_run.get(r[0], {}),
                "fields_truncated": bool(
                    columns
                    and self.column_scan_limit is not None
                    and r[11] > self.column_scan_limit
                ),
            }
            for r in rows
        ]
        return {"items": items, "total": total, "stats": stats}

    async def children(
        self, run_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Child runs of `run_id` (subflow/branches), oldest first."""
        result = await self.query(
            parent_run_id=run_id,
            sort="started_at",
            order="asc",
            limit=limit,
            offset=offset,
        )
        return list(result["items"])

    async def get_many(
        self,
        trace_ids: Sequence[str],
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> list[RunTrace]:
        """Bulk `get`: runs, spans and annotations in three SQL queries."""
        ids = list(dict.fromkeys(trace_ids))
        if not ids:
            return []
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, session_id, scope, parent_run_id, branch, metadata, "
                    "started_at, duration_ms, outcome, truncated, decisions, "
                    "invocation_id, invocation_scope, idempotency_key, "
                    "resumed_question_id, asked_question_ids, resumed_question_ids "
                    "FROM runs WHERE id = ANY(%s)",
                    (ids,),
                )
                run_rows = await cur.fetchall()
                spans_by_run: dict[str, list[Any]] = {}
                if span_limit != 0:
                    await cur.execute(
                        "SELECT run_id, agent, event_type, event_artifact_type, "
                        "latency_ms, error, started_at, reads, writes, relations, "
                        "llm_calls, produces, tools, event_artifact_id, contract, "
                        "operations, stage FROM spans WHERE run_id = ANY(%s) "
                        "ORDER BY run_id, id",
                        (ids,),
                    )
                    for row in await cur.fetchall():
                        spans_by_run.setdefault(row[0], []).append(
                            span_from_row(row[1:])
                        )
                annotations_by_run: dict[str, list[Any]] = {}
                await cur.execute(
                    "SELECT rt.run_id, rt.tag, rt.note, COALESCE(t.color, ''), "
                    "rt.created_at, rt.updated_at FROM run_tags rt "
                    "LEFT JOIN tags t ON t.name = rt.tag "
                    "WHERE rt.run_id = ANY(%s) ORDER BY rt.run_id, rt.created_at",
                    (ids,),
                )
                for row in await cur.fetchall():
                    annotations_by_run.setdefault(row[0], []).append(
                        tag_assignment_from_row(row[1:])
                    )
        finally:
            await conn.close()

        rows_by_id = {row[0]: row for row in run_rows}
        traces: list[RunTrace] = []
        for trace_id in ids:
            row = rows_by_id.get(trace_id)
            if row is None:
                continue
            all_spans = spans_by_run.get(trace_id, [])
            total = len(all_spans)
            if span_limit is None:
                spans = all_spans[span_offset:]
            else:
                spans = all_spans[span_offset : span_offset + span_limit]
            traces.append(
                RunTrace(
                    id=row[0],
                    session_id=row[1],
                    scope=row[2],
                    parent_run_id=row[3],
                    branch=row[4],
                    metadata=row[5] or {},
                    started_at=as_datetime(row[6]) or datetime.now(UTC),
                    duration_ms=row[7],
                    outcome=row[8],
                    spans=spans,
                    span_total=total,
                    span_offset=span_offset,
                    has_more_spans=span_offset + len(spans) < total,
                    trace_truncated=bool(row[9]),
                    annotations=annotations_by_run.get(trace_id, []),
                    decisions=decisions_from_value(row[10]),
                    invocation_id=str(row[11] or ""),
                    invocation_scope=str(row[12] or ""),
                    idempotency_key=str(row[13] or ""),
                    resumed_question_id=str(row[14] or "") if len(row) > 14 else "",
                    asked_question_ids=string_list(row[15]) if len(row) > 15 else [],
                    resumed_question_ids=string_list(row[16]) if len(row) > 16 else [],
                )
            )
        return traces

    async def get(
        self,
        trace_id: str,
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> RunTrace | None:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, session_id, scope, parent_run_id, branch, metadata, "
                    "started_at, duration_ms, outcome, truncated, decisions, "
                    "invocation_id, invocation_scope, idempotency_key, "
                    "resumed_question_id, asked_question_ids, resumed_question_ids "
                    "FROM runs WHERE id = %s",
                    (trace_id,),
                )
                row = await cur.fetchone()
                if row is None:
                    return None
                await cur.execute(
                    "SELECT COUNT(*) FROM spans WHERE run_id = %s", (trace_id,)
                )
                span_total = (await cur.fetchone())[0]
                span_sql = (
                    "SELECT agent, event_type, event_artifact_type, latency_ms, error, "
                    "started_at, reads, writes, relations, llm_calls, produces, tools, "
                    "event_artifact_id, contract, operations, stage "
                    "FROM spans WHERE run_id = %s ORDER BY id"
                )
                span_args: tuple[Any, ...] = (trace_id,)
                if span_limit is not None:
                    span_sql += " LIMIT %s OFFSET %s"
                    span_args = (trace_id, span_limit, span_offset)
                await cur.execute(span_sql, span_args)
                span_rows = await cur.fetchall()
                await cur.execute(
                    "SELECT rt.tag, rt.note, COALESCE(t.color, ''), "
                    "rt.created_at, rt.updated_at "
                    "FROM run_tags rt LEFT JOIN tags t ON t.name = rt.tag "
                    "WHERE rt.run_id = %s ORDER BY rt.created_at",
                    (trace_id,),
                )
                annotation_rows = await cur.fetchall()
        finally:
            await conn.close()

        spans = [span_from_row(row) for row in span_rows]
        annotations = [tag_assignment_from_row(row) for row in annotation_rows]
        return RunTrace(
            id=row[0],
            session_id=row[1],
            scope=row[2],
            parent_run_id=row[3],
            branch=row[4],
            metadata=row[5] or {},
            started_at=as_datetime(row[6]) or datetime.now(UTC),
            duration_ms=row[7],
            outcome=row[8],
            spans=spans,
            span_total=span_total,
            span_offset=span_offset,
            has_more_spans=span_offset + len(spans) < span_total,
            trace_truncated=bool(row[9]),
            annotations=annotations,
            decisions=decisions_from_value(row[10]),
            invocation_id=str(row[11] or ""),
            invocation_scope=str(row[12] or ""),
            idempotency_key=str(row[13] or ""),
            resumed_question_id=str(row[14] or "") if len(row) > 14 else "",
            asked_question_ids=string_list(row[15]) if len(row) > 15 else [],
            resumed_question_ids=string_list(row[16]) if len(row) > 16 else [],
        )

    async def field_values(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]:
        if not columns:
            return {}
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, session_id, started_at, outcome, "
                    "asked_question_ids, resumed_question_ids, "
                    "resumed_question_id FROM runs WHERE id = %s",
                    (run_id,),
                )
                row = await cur.fetchone()
                if row is None:
                    return {}
                meta = self._column_run(row)
                session_id = meta.session_id
                run_spans = (
                    await self._spans_by_run_cur(cur, [run_id], self.column_scan_limit)
                ).get(run_id, [])
                entries: list[tuple[ColumnRun, list[SpanArtifacts]]] = [
                    (meta, run_spans)
                ]
                needs_session = any(c.scope == "session" for c in columns)
                follows: set[Follow] = {
                    c.effective_follow() or "resumed_question"
                    for c in columns
                    if c.scope == "related_run"
                }
                needs_related = bool(follows)
                needs_timeline = any(c.source == "timeline" for c in columns)
                if session_id and (needs_session or needs_related or needs_timeline):
                    await cur.execute(
                        "SELECT id, session_id, started_at, outcome, "
                        "asked_question_ids, resumed_question_ids, "
                        "resumed_question_id FROM runs "
                        "WHERE session_id = %s ORDER BY started_at ASC, id ASC",
                        (session_id,),
                    )
                    session_metas = [
                        self._column_run(item) for item in await cur.fetchall()
                    ]
                    if len(session_metas) > self.max_session_runs:
                        half = max(1, self.max_session_runs // 2)
                        session_metas = session_metas[:half] + session_metas[-half:]
                    by_run = await self._spans_by_run_cur(
                        cur,
                        [item.id for item in session_metas],
                        self.column_scan_limit,
                    )
                    entries = [
                        (item, by_run.get(item.id, [])) for item in session_metas
                    ]
                    if not any(item.id == run_id for item in session_metas):
                        entries.append((meta, run_spans))
        finally:
            await conn.close()
        entries.sort(
            key=lambda item: (
                item[0].started_at.timestamp()
                if item[0].started_at is not None and item[0].started_at.tzinfo
                else (
                    item[0].started_at.replace(tzinfo=UTC).timestamp()
                    if item[0].started_at is not None
                    else 0.0
                ),
                item[0].id,
            )
        )
        session_spans: list[SpanArtifacts] | None = None
        if needs_session and entries:
            session_spans = []
            for item, spans in entries:
                session_spans.extend(spans)
                if item.id == run_id:
                    break
        related_spans: dict[str, list[SpanArtifacts] | None] | None = None
        if needs_related and entries:
            runs = [item for item, _ in entries]
            by_run_map = {item.id: spans for item, spans in entries}
            related_spans = {
                follow: related_spans_for_run(run_id, runs, by_run_map, follow=follow)
                for follow in follows
            }
        timeline_values: dict[str, str | None] | None = None
        if needs_timeline and entries:
            runs = [item for item, _ in entries]
            by_run_map = {item.id: spans for item, spans in entries}
            timeline_values = timeline_values_by_run(runs, by_run_map).get(run_id)
        return extract_columns(
            run_spans,
            columns,
            session_spans=session_spans,
            related_spans=related_spans,
            timeline_values=timeline_values,
        )

    async def artifact_runs(
        self,
        artifact_id: str,
        *,
        scope: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        await self._ensure_schema()
        where = [
            "(EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id AND ("
            "s.event_artifact_id = %s OR "
            "EXISTS (SELECT 1 FROM jsonb_array_elements(s.reads) r "
            "WHERE r->>'artifact_id' = %s) OR "
            "EXISTS (SELECT 1 FROM jsonb_array_elements(s.writes) w "
            "WHERE w->>'artifact_id' = %s) OR "
            "EXISTS (SELECT 1 FROM jsonb_array_elements(s.relations) rel "
            "WHERE rel->>'source_id' = %s OR rel->>'target_id' = %s)"
            ")) OR runs.asked_question_ids @> %s::jsonb "
            "OR runs.resumed_question_ids @> %s::jsonb)"
        ]
        args: list[Any] = [
            artifact_id,
            artifact_id,
            artifact_id,
            artifact_id,
            artifact_id,
            json.dumps([artifact_id]),
            json.dumps([artifact_id]),
        ]
        if scope is not None:
            where.append("runs.scope = %s")
            args.append(scope)
        where_sql = " WHERE " + " AND ".join(where)
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(f"SELECT COUNT(*) FROM runs{where_sql}", tuple(args))
                total = (await cur.fetchone())[0]
                await cur.execute(
                    "SELECT id, session_id, scope, parent_run_id, branch, metadata, "
                    "started_at, duration_ms, outcome, prompt_tokens, completion_tokens, "
                    "asked_question_ids, resumed_question_ids "
                    f"FROM runs{where_sql} ORDER BY started_at DESC, id DESC "
                    "LIMIT %s OFFSET %s",
                    (*args, limit, offset),
                )
                rows = await cur.fetchall()
                run_ids = [row[0] for row in rows]
                spans_by_run: dict[str, list[tuple[Any, ...]]] = {}
                if run_ids:
                    await cur.execute(
                        "SELECT run_id, agent, reads, writes, relations, "
                        "event_artifact_id, event_artifact_type FROM spans "
                        "WHERE run_id = ANY(%s) ORDER BY run_id, id",
                        (run_ids,),
                    )
                    for span_row in await cur.fetchall():
                        spans_by_run.setdefault(span_row[0], []).append(span_row[1:])
        finally:
            await conn.close()
        items: list[dict[str, Any]] = []
        for row in rows:
            occurrences = artifact_occurrences(
                artifact_id, spans_by_run.get(row[0], [])
            )
            for role, value in (
                ("asked_question", row[11]),
                ("resumed_question", row[12]),
            ):
                if artifact_id in string_list(value):
                    occurrences.append(
                        {
                            "role": role,
                            "op_type": role,
                            "version": 0,
                            "agent": "",
                            "data_type": "PendingQuestion",
                        }
                    )
            items.append(
                {
                    "id": row[0],
                    "session_id": row[1],
                    "scope": row[2],
                    "parent_run_id": row[3],
                    "branch": row[4],
                    "metadata": row[5] or {},
                    "started_at": row[6],
                    "duration_ms": round(row[7], 1),
                    "outcome": row[8],
                    "prompt_tokens": row[9],
                    "completion_tokens": row[10],
                    "occurrences": occurrences,
                }
            )
        return {"artifact_id": artifact_id, "items": items, "total": int(total)}

    async def sessions(
        self,
        *,
        scope: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        await self._ensure_schema()
        where = " WHERE session_id != ''"
        args: list[Any] = []
        if scope is not None:
            where += " AND scope = %s"
            args.append(scope)
        if q:
            where += " AND session_id LIKE %s ESCAPE '!'"
            args.append(like(q))
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"SELECT COUNT(DISTINCT session_id) FROM runs{where}",
                    tuple(args),
                )
                total = (await cur.fetchone())[0]
                await cur.execute(
                    "SELECT session_id, COUNT(*) AS runs, "
                    "COALESCE(SUM(duration_ms), 0), COALESCE(SUM(prompt_tokens), 0), "
                    "COALESCE(SUM(completion_tokens), 0), MAX(started_at), "
                    f"MIN(started_at) FROM runs{where} GROUP BY session_id "
                    "ORDER BY MAX(started_at) DESC LIMIT %s OFFSET %s",
                    (*args, limit, offset),
                )
                rows = await cur.fetchall()
        finally:
            await conn.close()
        items = [
            {
                "session_id": r[0],
                "runs": r[1],
                "duration_ms": round(r[2], 1),
                "prompt_tokens": r[3],
                "completion_tokens": r[4],
                "last_at": r[5],
                "first_at": r[6],
            }
            for r in rows
        ]
        return {"items": items, "total": total}

    async def hitl_questions(
        self,
        *,
        scope: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        agent: str | None = None,
        requested_by: str | None = None,
        answered_by: str | None = None,
        min_wait_ms: float | None = None,
        sort: str = "asked_at",
        order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        await self._ensure_schema()
        now = datetime.now(UTC)
        now_iso = now.isoformat()
        where: list[str] = []
        args: list[Any] = []
        if scope is not None:
            where.append("scope = %s")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = %s")
            args.append(session_id)
        if status == "answered":
            where.append("answered = 1")
        elif status == "waiting":
            where.append("answered = 0 AND (expires_at = '' OR expires_at > %s)")
            args.append(now_iso)
        elif status == "expired":
            where.append("answered = 0 AND expires_at != '' AND expires_at <= %s")
            args.append(now_iso)
        if kind is not None:
            where.append("kind = %s")
            args.append(kind)
        if agent is not None:
            where.append("asked_agent = %s")
            args.append(agent)
        if requested_by is not None:
            where.append("requested_by = %s")
            args.append(requested_by)
        if answered_by is not None:
            where.append("answered_by = %s")
            args.append(answered_by)
        if min_wait_ms is not None:
            cutoff = (now - timedelta(milliseconds=min_wait_ms)).isoformat()
            where.append(
                "((answered = 1 AND COALESCE(wait_ms, 0) >= %s) OR "
                "(answered = 0 AND asked_at != '' AND asked_at <= %s))"
            )
            args.extend([min_wait_ms, cutoff])
        if q:
            pattern = like(q)
            where.append(
                "("
                "question LIKE %s ESCAPE '!' OR resolution LIKE %s ESCAPE '!' OR "
                "question_id LIKE %s ESCAPE '!' OR session_id LIKE %s ESCAPE '!' OR "
                "kind LIKE %s ESCAPE '!' OR asked_agent LIKE %s ESCAPE '!' OR "
                "requested_by LIKE %s ESCAPE '!' OR answered_by LIKE %s ESCAPE '!' OR "
                "asked_in_run_id LIKE %s ESCAPE '!' OR "
                "answered_in_run_id LIKE %s ESCAPE '!')"
            )
            args.extend([pattern] * 10)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        sort_map = {
            "asked_at": "asked_at",
            "answered_at": "answered_at",
            "updated_at": "updated_at",
            "status": "answered",
            "question": "question",
            "session_id": "session_id",
            "kind": "kind",
            "wait_ms": "wait_ms",
        }
        sort_col = sort_map.get(sort, "asked_at")
        direction = "ASC" if order.lower() == "asc" else "DESC"
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*), "
                    "COALESCE(SUM(CASE WHEN answered = 0 AND "
                    "(expires_at = '' OR expires_at > %s) THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN answered = 1 THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN answered = 0 AND expires_at != '' "
                    "AND expires_at <= %s THEN 1 ELSE 0 END), 0), "
                    "COUNT(DISTINCT session_id), "
                    "AVG(CASE WHEN answered = 1 THEN wait_ms END) "
                    f"FROM hitl_questions{where_sql}",
                    (now_iso, now_iso, *args),
                )
                stats_row = await cur.fetchone()
                await cur.execute(
                    f"SELECT {', '.join(HITL_COLUMNS)} "
                    f"FROM hitl_questions{where_sql} "
                    f"ORDER BY {sort_col} {direction}, question_id ASC "
                    "LIMIT %s OFFSET %s",
                    (*args, limit, offset),
                )
                rows = await cur.fetchall()
        finally:
            await conn.close()
        items = [
            decode_hitl_row(dict(zip(HITL_COLUMNS, row, strict=False)), now=now)
            for row in rows
        ]
        return {
            "items": items,
            "total": int(stats_row[0] or 0),
            "stats": {
                "total": int(stats_row[0] or 0),
                "waiting": int(stats_row[1] or 0),
                "answered": int(stats_row[2] or 0),
                "expired": int(stats_row[3] or 0),
                "sessions": int(stats_row[4] or 0),
                "avg_wait_ms": (
                    round(float(stats_row[5]), 1) if stats_row[5] is not None else None
                ),
            },
        }

    async def quarantine_queue(
        self,
        *,
        scope: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        owner: str | None = None,
        q: str | None = None,
        min_age_ms: float | None = None,
        sort: str = "asked_at",
        order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        await self._ensure_schema()
        now = datetime.now(UTC)
        where: list[str] = []
        args: list[Any] = []
        if scope is not None:
            where.append("scope = %s")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = %s")
            args.append(session_id)
        if status == "unresolved":
            where.append("disposition = ''")
        elif status == "resolved":
            where.append("disposition != ''")
        elif status in QUARANTINE_DISPOSITIONS:
            where.append("disposition = %s")
            args.append(status)
        if owner is not None:
            where.append("owner = %s")
            args.append(owner)
        if min_age_ms is not None:
            cutoff = (now - timedelta(milliseconds=min_age_ms)).isoformat()
            where.append("asked_at != '' AND asked_at <= %s")
            args.append(cutoff)
        if q:
            pattern = like(q)
            where.append(
                "("
                "marker_id LIKE %s ESCAPE '!' OR expectation_id LIKE %s ESCAPE '!' OR "
                "artifact_id LIKE %s ESCAPE '!' OR artifact_type LIKE %s ESCAPE '!' OR "
                "reason LIKE %s ESCAPE '!' OR owner LIKE %s ESCAPE '!' OR "
                "session_id LIKE %s ESCAPE '!' OR asked_agent LIKE %s ESCAPE '!' OR "
                "asked_in_run_id LIKE %s ESCAPE '!' OR "
                "disposition_actor LIKE %s ESCAPE '!' OR "
                "disposition_reason LIKE %s ESCAPE '!')"
            )
            args.extend([pattern] * 11)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        sort_map = {
            "asked_at": "asked_at",
            "age_ms": "asked_at",
            "updated_at": "updated_at",
            "status": "disposition",
            "owner": "owner",
            "expectation_id": "expectation_id",
            "artifact_id": "artifact_id",
            "session_id": "session_id",
            "marker_id": "marker_id",
        }
        sort_col = sort_map.get(sort, "asked_at")
        direction = "ASC" if order.lower() == "asc" else "DESC"
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT COUNT(*), "
                    "COALESCE(SUM(CASE WHEN disposition = '' THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN disposition != '' THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN disposition = 'acknowledged' "
                    "THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN disposition = 'compensated' "
                    "THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN disposition = 'released' "
                    "THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN disposition = 'expired' "
                    "THEN 1 ELSE 0 END), 0), "
                    "COUNT(DISTINCT session_id) "
                    f"FROM quarantine_items{where_sql}",
                    tuple(args),
                )
                stats_row = await cur.fetchone()
                await cur.execute(
                    f"SELECT {', '.join(QUARANTINE_COLUMNS)} "
                    f"FROM quarantine_items{where_sql} "
                    f"ORDER BY {sort_col} {direction}, marker_id ASC "
                    "LIMIT %s OFFSET %s",
                    (*args, limit, offset),
                )
                rows = await cur.fetchall()
        finally:
            await conn.close()
        items = [
            decode_quarantine_row(
                dict(zip(QUARANTINE_COLUMNS, row, strict=False)), now=now
            )
            for row in rows
        ]
        return {
            "items": items,
            "total": int(stats_row[0] or 0),
            "stats": {
                "total": int(stats_row[0] or 0),
                "unresolved": int(stats_row[1] or 0),
                "resolved": int(stats_row[2] or 0),
                "acknowledged": int(stats_row[3] or 0),
                "compensated": int(stats_row[4] or 0),
                "released": int(stats_row[5] or 0),
                "expired": int(stats_row[6] or 0),
                "sessions": int(stats_row[7] or 0),
            },
        }

    async def record_quarantine_disposition(
        self,
        marker_id: str,
        *,
        disposition: str,
        actor: str,
        reason: str,
        note: str = "",
        scope: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any] | None:
        if disposition not in QUARANTINE_DISPOSITIONS:
            raise ValueError(
                "quarantine disposition must be one of: "
                f"{', '.join(QUARANTINE_DISPOSITIONS)}"
            )
        marker_id = str(marker_id or "").strip()
        if not marker_id:
            raise ValueError("marker_id must be non-empty")
        actor = str(actor or "").strip()
        reason = str(reason or "").strip()
        if not actor:
            raise ValueError("quarantine disposition actor must be non-empty")
        if not reason:
            raise ValueError("quarantine disposition reason must be non-empty")
        await self._ensure_schema()
        where = ["marker_id = %s"]
        args: list[Any] = [marker_id]
        if scope is not None:
            where.append("scope = %s")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = %s")
            args.append(session_id)
        where_sql = " AND ".join(where)
        now = datetime.now(UTC)
        now_iso = now.isoformat()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"SELECT {', '.join(QUARANTINE_COLUMNS)} "
                    f"FROM quarantine_items WHERE {where_sql} "
                    "ORDER BY scope ASC, session_id ASC",
                    tuple(args),
                )
                rows = await cur.fetchall()
                if not rows:
                    return None
                await cur.execute(
                    "UPDATE quarantine_items SET disposition = %s, "
                    "disposition_actor = %s, disposition_reason = %s, "
                    "disposition_note = %s, disposed_at = %s, updated_at = %s "
                    f"WHERE {where_sql}",
                    (
                        disposition,
                        actor,
                        reason,
                        str(note or ""),
                        now_iso,
                        now_iso,
                        *args,
                    ),
                )
            await conn.commit()
        finally:
            await conn.close()
        merged = dict(zip(QUARANTINE_COLUMNS, rows[0], strict=False))
        merged.update(
            {
                "disposition": disposition,
                "disposition_actor": actor,
                "disposition_reason": reason,
                "disposition_note": str(note or ""),
                "disposed_at": now_iso,
                "updated_at": now_iso,
            }
        )
        return decode_quarantine_row(merged, now=now)

    async def list_tags(self) -> list[dict[str, Any]]:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT t.name, t.color, COUNT(rt.run_id)::int, t.created_at "
                    "FROM tags t LEFT JOIN run_tags rt ON rt.tag = t.name "
                    "GROUP BY t.name, t.color, t.created_at "
                    "ORDER BY COUNT(rt.run_id) DESC, t.name ASC"
                )
                rows = await cur.fetchall()
        finally:
            await conn.close()
        return [
            {
                "name": r[0],
                "color": r[1],
                "count": r[2],
                "created_at": (
                    r[3].isoformat() if isinstance(r[3], datetime) else str(r[3] or "")
                ),
            }
            for r in rows
        ]

    async def tag_runs(
        self,
        run_ids: list[str],
        tag: str,
        *,
        note: str = "",
        color: str = "",
    ) -> int:
        tag = tag.strip()
        if not tag or not run_ids:
            return 0
        await self._ensure_schema()
        now = datetime.now(UTC)
        placeholders = ",".join("%s" for _ in run_ids)
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                # Only real runs are annotated, so a typo'd id can never seed
                # the vocabulary with a tag that matches nothing.
                await cur.execute(
                    f"SELECT id FROM runs WHERE id IN ({placeholders})",
                    tuple(run_ids),
                )
                existing = [r[0] for r in await cur.fetchall()]
                if not existing:
                    return 0
                await cur.execute(
                    "INSERT INTO tags (name, color, created_at) VALUES (%s, %s, %s) "
                    "ON CONFLICT(name) DO NOTHING",
                    (tag, color, now),
                )
                count = 0
                for run_id in existing:
                    await cur.execute(
                        "INSERT INTO run_tags "
                        "(run_id, tag, note, created_at, updated_at) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT(run_id, tag) DO UPDATE SET "
                        "note = EXCLUDED.note, updated_at = EXCLUDED.updated_at",
                        (run_id, tag, note, now, now),
                    )
                    count += cur.rowcount
            await conn.commit()
        finally:
            await conn.close()
        return count

    async def untag_runs(self, run_ids: list[str], tag: str) -> int:
        if not run_ids:
            return 0
        await self._ensure_schema()
        placeholders = ",".join("%s" for _ in run_ids)
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"DELETE FROM run_tags WHERE tag = %s "
                    f"AND run_id IN ({placeholders})",
                    (tag, *run_ids),
                )
                count = cur.rowcount
            await conn.commit()
        finally:
            await conn.close()
        return count

    async def rename_tag(self, old: str, new: str) -> None:
        new = new.strip()
        if not new or old == new:
            return
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO tags (name, color, created_at) "
                    "SELECT %s, color, created_at FROM tags WHERE name = %s "
                    "ON CONFLICT(name) DO NOTHING",
                    (new, old),
                )
                # A run may already carry both tags — drop the old assignment
                # there first so the update cannot violate the primary key.
                await cur.execute(
                    "DELETE FROM run_tags WHERE tag = %s AND run_id IN "
                    "(SELECT run_id FROM run_tags WHERE tag = %s)",
                    (old, new),
                )
                await cur.execute(
                    "UPDATE run_tags SET tag = %s WHERE tag = %s", (new, old)
                )
                await cur.execute("DELETE FROM tags WHERE name = %s", (old,))
            await conn.commit()
        finally:
            await conn.close()

    async def set_tag_color(self, name: str, color: str) -> None:
        await self._ensure_schema()
        now = datetime.now(UTC)
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO tags (name, color, created_at) VALUES (%s, %s, %s) "
                    "ON CONFLICT(name) DO UPDATE SET color = EXCLUDED.color",
                    (name, color, now),
                )
            await conn.commit()
        finally:
            await conn.close()

    async def delete_tag(self, name: str) -> None:
        await self._ensure_schema()
        conn = await self._connect()
        try:
            async with conn.cursor() as cur:
                await cur.execute("DELETE FROM tags WHERE name = %s", (name,))
            await conn.commit()
        finally:
            await conn.close()
