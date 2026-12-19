"""Trace sinks: what accepts a finished `RunTrace`.

`TraceStore` is the SQLite sink (`runs`/`spans`/`tags`/`run_tags` tables),
`PostgresStore` the Postgres one. Both expose an async interface
(`export`/`query`/`get`, plus the annotation methods) — SQLite keeps its sync
`sqlite3` core and bridges it with `asyncio.to_thread`, so the whole tracing
surface is uniform `async` (this is what makes a web dashboard over Postgres
possible). Langfuse is a separate `Tracer` subclass.

Tags are **reviewer annotations** (§54): the runtime never writes them; the
dashboard attaches them to a run *after* inspecting it, so runs can later be
found by tag and acted on (prompt/behaviour fixes). They live in two tables —
`tags` (the managed vocabulary: name + colour) and `run_tags` (assignments:
run, tag, note, timestamps) — mirrored by both backends.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from ._shared import (
    SORT_COLUMNS,
    decisions_from_value,
    iso,
    like,
    run_insert_values,
    span_from_row,
    span_insert_values,
    string_list,
    tag_assignment_from_row,
)
from .columns import SpanArtifacts, TraceColumn, extract_columns
from .models import (
    ArtifactRef,
    RunTrace,
)
from .retention import RetentionPolicy


class TraceSink(Protocol):
    """Async interface for trace sinks (SQLite, Postgres, Langfuse…)."""

    async def export(self, trace: RunTrace) -> None: ...


class TraceReader(Protocol):
    """Async read interface used by the web dashboard (§54)."""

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
        sort: str = "started_at",
        order: str = "desc",
        columns: Sequence[TraceColumn] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]: ...

    async def children(
        self, run_id: str, *, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]: ...

    async def get(
        self,
        trace_id: str,
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> RunTrace | None: ...

    async def field_values(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]: ...

    async def sessions(
        self,
        *,
        scope: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]: ...


class TraceAnnotator(Protocol):
    """Async annotation interface: the reviewer workflow the dashboard drives."""

    async def list_tags(self) -> list[dict[str, Any]]: ...

    async def tag_runs(
        self,
        run_ids: list[str],
        tag: str,
        *,
        note: str = "",
        color: str = "",
    ) -> int: ...

    async def untag_runs(self, run_ids: list[str], tag: str) -> int: ...

    async def rename_tag(self, old: str, new: str) -> None: ...

    async def set_tag_color(self, name: str, color: str) -> None: ...

    async def delete_tag(self, name: str) -> None: ...


class TraceStoreProtocol(TraceReader, TraceAnnotator, Protocol):
    """What `create_trace_router` needs: read + annotate."""


class TraceStore:
    """SQLite trace sink: writes `RunTrace` and can serve them back.

    The `sqlite3` connection is used from a single worker thread: public
    methods are async and delegate to sync implementations via
    `asyncio.to_thread`. Pass `bridge=None` only inside tests that drive the
    sync core directly.
    """

    def __init__(
        self,
        path: str = "traces.db",
        *,
        timeout: float = 10.0,
        max_runs: int | None = 200,
        column_scan_limit: int | None = 1000,
        max_session_runs: int = 50,
        retention: RetentionPolicy | None = None,
    ):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.retention = retention or RetentionPolicy(max_runs=max_runs)
        self.max_runs = self.retention.max_runs
        self.column_scan_limit = column_scan_limit
        self.max_session_runs = max_session_runs
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=timeout)
        self._closed = False
        self._create_schema()
        self._migrate()

    def close(self) -> None:
        """Close the connection (idempotent)."""
        if self._closed:
            return
        self._closed = True
        self._conn.close()

    def __enter__(self) -> TraceStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    async def __aenter__(self) -> TraceStore:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL DEFAULT '',
                parent_run_id TEXT NOT NULL DEFAULT '',
                branch TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                started_at REAL NOT NULL,
                duration_ms REAL NOT NULL,
                outcome TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                truncated INTEGER NOT NULL DEFAULT 0,
                decisions TEXT NOT NULL DEFAULT '[]',
                invocation_id TEXT NOT NULL DEFAULT '',
                invocation_scope TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                resumed_question_id TEXT NOT NULL DEFAULT '',
                asked_question_ids TEXT NOT NULL DEFAULT '[]',
                resumed_question_ids TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS spans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES runs(id),
                agent TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT '',
                event_artifact_type TEXT NOT NULL DEFAULT '',
                latency_ms REAL NOT NULL DEFAULT 0,
                error TEXT,
                started_at REAL,
                reads TEXT NOT NULL DEFAULT '[]',
                writes TEXT NOT NULL DEFAULT '[]',
                relations TEXT NOT NULL DEFAULT '[]',
                llm_calls TEXT NOT NULL DEFAULT '[]',
                produces TEXT NOT NULL DEFAULT '[]',
                tools TEXT NOT NULL DEFAULT '[]',
                event_artifact_id TEXT NOT NULL DEFAULT '',
                contract TEXT NOT NULL DEFAULT '{}',
                operations TEXT NOT NULL DEFAULT '[]',
                stage TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS tags (
                name TEXT PRIMARY KEY,
                color TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_tags (
                run_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (run_id, tag)
            );
            CREATE INDEX IF NOT EXISTS idx_spans_run ON spans(run_id);
            CREATE INDEX IF NOT EXISTS idx_run_tags_tag ON run_tags(tag);
            CREATE INDEX IF NOT EXISTS idx_run_tags_run ON run_tags(run_id);
            """
        )
        self._conn.commit()

    def _migrate(self) -> None:
        """Adds columns that appeared after the old schema (like teff)."""
        try:
            cols = {row[1] for row in self._conn.execute("PRAGMA table_info(spans)")}
        except sqlite3.OperationalError:
            return
        if "llm_calls" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN llm_calls TEXT NOT NULL DEFAULT '[]'"
            )
        if "relations" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN relations TEXT NOT NULL DEFAULT '[]'"
            )
        if "started_at" not in cols:
            self._conn.execute("ALTER TABLE spans ADD COLUMN started_at REAL")
        if "produces" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN produces TEXT NOT NULL DEFAULT '[]'"
            )
        if "event_artifact_type" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN event_artifact_type TEXT NOT NULL DEFAULT ''"
            )
        if "tools" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN tools TEXT NOT NULL DEFAULT '[]'"
            )
        if "event_artifact_id" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN event_artifact_id TEXT NOT NULL DEFAULT ''"
            )
        if "contract" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN contract TEXT NOT NULL DEFAULT '{}'"
            )
        if "operations" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'"
            )
        if "stage" not in cols:
            self._conn.execute(
                "ALTER TABLE spans ADD COLUMN stage TEXT NOT NULL DEFAULT ''"
            )
        run_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(runs)")}
        if "scope" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN scope TEXT NOT NULL DEFAULT ''"
            )
        if "metadata" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'"
            )
        if "parent_run_id" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN parent_run_id TEXT NOT NULL DEFAULT ''"
            )
        if "branch" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN branch TEXT NOT NULL DEFAULT ''"
            )
        if "prompt_tokens" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN prompt_tokens INTEGER NOT NULL DEFAULT 0"
            )
        if "completion_tokens" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN completion_tokens INTEGER NOT NULL DEFAULT 0"
            )
        if "truncated" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0"
            )
        if "decisions" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN decisions TEXT NOT NULL DEFAULT '[]'"
            )
        for column in ("invocation_id", "invocation_scope", "idempotency_key"):
            if column not in run_cols:
                self._conn.execute(
                    f"ALTER TABLE runs ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )
        if "resumed_question_id" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN resumed_question_id "
                "TEXT NOT NULL DEFAULT ''"
            )
        for column in ("asked_question_ids", "resumed_question_ids"):
            if column not in run_cols:
                self._conn.execute(
                    f"ALTER TABLE runs ADD COLUMN {column} TEXT NOT NULL DEFAULT '[]'"
                )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_runs_scope_started "
            "ON runs(scope, started_at DESC)"
        )
        self._conn.commit()

    # ---- async public API (bridged to the sync core) ----------------------- #

    async def export(self, trace: RunTrace) -> None:
        await asyncio.to_thread(self._export_sync, trace)

    async def prune(
        self,
        keep: int | None = None,
        *,
        scope: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """Apply the retention policy (or override `max_runs` with `keep`).

        `scope=` limits pruning to one workspace; the default keeps the
        historical global behavior.
        """
        return await asyncio.to_thread(
            self._prune_sync, keep, scope=scope, dry_run=dry_run
        )

    async def scopes(self) -> list[str]:
        """Distinct non-empty trace scopes, sorted."""
        return await asyncio.to_thread(self._scopes_sync)

    async def scope_stats(self) -> list[dict[str, Any]]:
        """Per-scope run counts and aggregate token/duration totals."""
        return await asyncio.to_thread(self._scope_stats_sync)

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
        sort: str = "started_at",
        order: str = "desc",
        columns: Sequence[TraceColumn] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._query_sync,
            session_id,
            scope,
            outcome,
            branch,
            parent_run_id,
            tags,
            tag_mode,
            q,
            sort,
            order,
            columns,
            limit,
            offset,
        )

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

    async def get(
        self,
        trace_id: str,
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> RunTrace | None:
        return await asyncio.to_thread(
            self._get_sync, trace_id, span_limit=span_limit, span_offset=span_offset
        )

    async def field_values(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]:
        return await asyncio.to_thread(self._field_values_for_run_sync, run_id, columns)

    async def sessions(
        self,
        *,
        scope: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._sessions_sync, scope, q, limit, offset)

    async def delete_run(self, trace_id: str) -> bool:
        """Deletes one run and its spans/tags; returns whether it existed."""
        return await asyncio.to_thread(self._delete_run_sync, trace_id)

    async def delete_session(self, session_id: str) -> int:
        """Deletes every run of a session; returns the number removed."""
        return await asyncio.to_thread(self._delete_session_sync, session_id)

    async def list_tags(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_tags_sync)

    async def tag_runs(
        self,
        run_ids: list[str],
        tag: str,
        *,
        note: str = "",
        color: str = "",
    ) -> int:
        return await asyncio.to_thread(self._tag_runs_sync, run_ids, tag, note, color)

    async def untag_runs(self, run_ids: list[str], tag: str) -> int:
        return await asyncio.to_thread(self._untag_runs_sync, run_ids, tag)

    async def rename_tag(self, old: str, new: str) -> None:
        await asyncio.to_thread(self._rename_tag_sync, old, new)

    async def set_tag_color(self, name: str, color: str) -> None:
        await asyncio.to_thread(self._set_tag_color_sync, name, color)

    async def delete_tag(self, name: str) -> None:
        await asyncio.to_thread(self._delete_tag_sync, name)

    # ---- sync core --------------------------------------------------------- #

    def _export_sync(self, trace: RunTrace) -> None:
        try:
            self._conn.execute(
                "INSERT INTO runs (id, session_id, scope, parent_run_id, branch, "
                "metadata, started_at, duration_ms, outcome, prompt_tokens, "
                "completion_tokens, truncated, decisions, invocation_id, "
                "invocation_scope, idempotency_key, resumed_question_id, "
                "asked_question_ids, resumed_question_ids) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                run_insert_values(trace, timestamp=lambda moment: moment.timestamp()),
            )
            for span in trace.spans:
                self._conn.execute(
                    "INSERT INTO spans (run_id, agent, event_type, event_artifact_type, "
                    "latency_ms, error, started_at, reads, writes, relations, llm_calls, "
                    "produces, tools, event_artifact_id, contract, operations, stage) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    span_insert_values(
                        trace.id,
                        span,
                        timestamp=lambda moment: moment.timestamp(),
                        jsonify=json.dumps,
                    ),
                )
            # Insert and retention commit together: a prune failure rolls the
            # run back instead of leaving it stored with retention unapplied.
            self._prune_sync(commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _delete_run_sync(self, trace_id: str) -> bool:
        exists = self._conn.execute(
            "SELECT 1 FROM runs WHERE id = ?", (trace_id,)
        ).fetchone()
        if exists is None:
            return False
        self._conn.execute("DELETE FROM spans WHERE run_id = ?", (trace_id,))
        self._conn.execute("DELETE FROM run_tags WHERE run_id = ?", (trace_id,))
        self._conn.execute("DELETE FROM runs WHERE id = ?", (trace_id,))
        self._conn.commit()
        return True

    def _delete_session_sync(self, session_id: str) -> int:
        rows = self._conn.execute(
            "SELECT id FROM runs WHERE session_id = ?", (session_id,)
        ).fetchall()
        ids = [r[0] for r in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        self._conn.execute(
            f"DELETE FROM spans WHERE run_id IN ({placeholders})", tuple(ids)
        )
        self._conn.execute(
            f"DELETE FROM run_tags WHERE run_id IN ({placeholders})", tuple(ids)
        )
        self._conn.execute(f"DELETE FROM runs WHERE id IN ({placeholders})", tuple(ids))
        self._conn.commit()
        return len(ids)

    def _scopes_sync(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT scope FROM runs WHERE scope != '' ORDER BY scope"
        ).fetchall()
        return [str(row[0]) for row in rows]

    def _scope_stats_sync(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT scope, COUNT(*), "
            "SUM(CASE WHEN outcome != 'completed' THEN 1 ELSE 0 END), "
            "COALESCE(SUM(prompt_tokens), 0), "
            "COALESCE(SUM(completion_tokens), 0), "
            "COALESCE(SUM(duration_ms), 0), MAX(started_at) "
            "FROM runs GROUP BY scope ORDER BY MAX(started_at) DESC"
        ).fetchall()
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
            for row in rows
        ]

    def _prune_sync(
        self,
        keep: int | None = None,
        *,
        commit: bool = True,
        scope: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """Applies `RetentionPolicy` (or `keep` as a `max_runs` override)."""
        policy = self.retention
        if keep is not None:
            policy = type(policy)(
                max_runs=keep,
                max_age_days=policy.max_age_days,
                keep_failed=policy.keep_failed,
                keep_tags=policy.keep_tags,
            )
        if policy.max_runs is None and policy.max_age_days is None:
            return 0
        where = " WHERE scope = ?" if scope is not None else ""
        args: tuple[Any, ...] = (scope,) if scope is not None else ()
        rows = self._conn.execute(
            f"SELECT id, outcome, started_at FROM runs{where} ORDER BY started_at DESC",
            args,
        ).fetchall()
        tags: dict[str, set[str]] = {}
        for run_id, tag in self._conn.execute("SELECT run_id, tag FROM run_tags"):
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
        delete_ids = [
            run_id
            for run_id, _outcome, started in unprotected
            if (policy.max_runs is not None and run_id not in keep_ids)
            or (cutoff is not None and started < cutoff.timestamp())
        ]
        if dry_run or not delete_ids:
            return len(delete_ids)
        placeholders = ",".join("?" for _ in delete_ids)
        args = tuple(delete_ids)
        self._conn.execute(f"DELETE FROM spans WHERE run_id IN ({placeholders})", args)
        self._conn.execute(
            f"DELETE FROM run_tags WHERE run_id IN ({placeholders})", args
        )
        cur = self._conn.execute(f"DELETE FROM runs WHERE id IN ({placeholders})", args)
        if commit:
            self._conn.commit()
        return cur.rowcount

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
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        if session_id is not None:
            where.append("session_id = ?")
            args.append(session_id)
        if scope is not None:
            where.append("scope = ?")
            args.append(scope)
        if outcome is not None:
            where.append("outcome = ?")
            args.append(outcome)
        if branch is not None:
            where.append("branch = ?")
            args.append(branch)
        if parent_run_id is not None:
            where.append("parent_run_id = ?")
            args.append(parent_run_id)
        if tags:
            placeholders = ",".join("?" for _ in tags)
            if tag_mode == "all":
                where.append(
                    "(SELECT COUNT(*) FROM run_tags rt WHERE rt.run_id = runs.id "
                    f"AND rt.tag IN ({placeholders})) = ?"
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
                "(runs.id LIKE ? ESCAPE '!' OR runs.session_id LIKE ? ESCAPE '!' "
                "OR runs.outcome LIKE ? ESCAPE '!' "
                "OR EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id "
                "AND (s.agent LIKE ? ESCAPE '!' OR s.error LIKE ? ESCAPE '!')))"
            )
            args.extend([pattern, pattern, pattern, pattern, pattern])
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        return where_sql, args

    def _tags_by_run(self, run_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        rows = self._conn.execute(
            "SELECT rt.run_id, rt.tag, rt.note, COALESCE(t.color, '') "
            f"FROM run_tags rt LEFT JOIN tags t ON t.name = rt.tag "
            f"WHERE rt.run_id IN ({placeholders}) ORDER BY rt.created_at",
            tuple(run_ids),
        ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for run_id, tag, note, color in rows:
            out.setdefault(run_id, []).append(
                {"tag": tag, "note": note, "color": color}
            )
        return out

    def _query_sync(
        self,
        session_id: str | None,
        scope: str | None,
        outcome: str | None,
        branch: str | None,
        parent_run_id: str | None,
        tags: list[str] | None,
        tag_mode: str,
        q: str | None,
        sort: str,
        order: str,
        columns: Sequence[TraceColumn] | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        """Latest traces with filters and pagination (§54).

        Returns ``{"items": [...], "total": n}``, where total is before pagination.
        """
        where_sql, args = self._where(
            session_id, scope, outcome, branch, parent_run_id, tags, tag_mode, q
        )
        sort_col = SORT_COLUMNS.get(sort, "started_at")
        direction = "ASC" if order.lower() == "asc" else "DESC"

        totals = self._conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(duration_ms), 0), "
            f"COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0) "
            f"FROM runs{where_sql}",
            tuple(args),
        ).fetchone()
        total = totals[0]
        stats = {
            "runs": totals[0],
            "duration_ms": round(totals[1], 1),
            "prompt_tokens": totals[2],
            "completion_tokens": totals[3],
        }
        rows = self._conn.execute(
            f"SELECT id, session_id, scope, parent_run_id, branch, metadata, "
            f"started_at, duration_ms, outcome, prompt_tokens, completion_tokens, "
            f"(SELECT COUNT(*) FROM spans WHERE run_id = runs.id) AS spans_count, "
            f"resumed_question_id, asked_question_ids, resumed_question_ids "
            f"FROM runs{where_sql} ORDER BY {sort_col} {direction} LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        run_ids = [row[0] for row in rows]
        tags_by_run = self._tags_by_run(run_ids)
        fields_by_run = (
            self._field_values(run_ids, {row[0]: row[1] for row in rows}, columns)
            if columns
            else {}
        )
        items = [
            {
                "id": row[0],
                "session_id": row[1],
                "scope": row[2],
                "parent_run_id": row[3],
                "branch": row[4],
                "metadata": json.loads(row[5] or "{}"),
                "started_at": row[6],
                "duration_ms": round(row[7], 1),
                "outcome": row[8],
                "prompt_tokens": row[9],
                "completion_tokens": row[10],
                "spans": row[11],
                "resumed_question_id": str(row[12] or "") if len(row) > 12 else "",
                "asked_question_ids": (string_list(row[13]) if len(row) > 13 else []),
                "resumed_question_ids": (string_list(row[14]) if len(row) > 14 else []),
                "tags": tags_by_run.get(row[0], []),
                "fields": fields_by_run.get(row[0], {}),
                "fields_truncated": bool(
                    columns
                    and self.column_scan_limit is not None
                    and row[11] > self.column_scan_limit
                ),
            }
            for row in rows
        ]
        return {"items": items, "total": total, "stats": stats}

    def _run_span_artifacts(
        self, run_ids: list[str], *, limit: int | None = None
    ) -> dict[str, list[SpanArtifacts]]:
        spans_by_run: dict[str, list[SpanArtifacts]] = {}
        for run_id in run_ids:
            sql = "SELECT agent, reads, writes FROM spans WHERE run_id = ? ORDER BY id"
            args: tuple[Any, ...] = (run_id,)
            if limit is not None:
                sql += " LIMIT ?"
                args = (run_id, limit)
            for agent, reads, writes in self._conn.execute(sql, args).fetchall():
                spans_by_run.setdefault(run_id, []).append(
                    SpanArtifacts(
                        agent=agent,
                        reads=[ArtifactRef(**d) for d in json.loads(reads)],
                        writes=[ArtifactRef(**d) for d in json.loads(writes)],
                    )
                )
        return spans_by_run

    def _session_span_artifacts(
        self, session_ids: list[str]
    ) -> dict[str, list[tuple[str, list[SpanArtifacts]]]]:
        """Per session, its runs' spans in chronological run order.

        Kept as `[(run_id, spans), …]` (not flattened) so a column can be
        resolved *as of* a specific run: only runs up to and including it.
        """
        if not session_ids:
            return {}
        placeholders = ",".join("?" for _ in session_ids)
        run_rows = self._conn.execute(
            "SELECT id, session_id FROM runs "
            f"WHERE session_id IN ({placeholders}) ORDER BY started_at ASC, id ASC",
            tuple(session_ids),
        ).fetchall()
        if len(run_rows) > self.max_session_runs:
            half = max(1, self.max_session_runs // 2)
            run_rows = run_rows[:half] + run_rows[-half:]
        spans_by_run = self._run_span_artifacts(
            [r[0] for r in run_rows], limit=self.column_scan_limit
        )
        out: dict[str, list[tuple[str, list[SpanArtifacts]]]] = {}
        for session_id in session_ids:
            out[session_id] = [
                (run_id, spans_by_run.get(run_id, []))
                for run_id, sid in run_rows
                if sid == session_id
            ]
        return out

    @staticmethod
    def _session_prefix(
        ordered: list[tuple[str, list[SpanArtifacts]]], run_id: str
    ) -> list[SpanArtifacts]:
        """Every span of the session up to and including `run_id`."""
        out: list[SpanArtifacts] = []
        for rid, spans in ordered:
            out.extend(spans)
            if rid == run_id:
                break
        return out

    def _field_values_for_run_sync(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]:
        row = self._conn.execute(
            "SELECT session_id FROM runs WHERE id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return {}
        return self._field_values([run_id], {run_id: row[0]}, columns).get(run_id, {})

    def _field_values(
        self,
        run_ids: list[str],
        run_sessions: dict[str, str],
        columns: Sequence[TraceColumn],
    ) -> dict[str, dict[str, str]]:
        """Computes the configured artifact columns for each run (page-scoped)."""
        if not run_ids:
            return {}
        spans_by_run = self._run_span_artifacts(run_ids, limit=self.column_scan_limit)
        needs_session = any(column.scope == "session" for column in columns)
        session_order: dict[str, list[tuple[str, list[SpanArtifacts]]]] = {}
        if needs_session:
            sessions = sorted({s for s in run_sessions.values() if s})
            session_order = self._session_span_artifacts(sessions)
        out: dict[str, dict[str, str]] = {}
        for run_id in run_ids:
            session_spans: list[SpanArtifacts] | None = None
            if needs_session:
                ordered = session_order.get(run_sessions.get(run_id, ""))
                if ordered is not None:
                    session_spans = self._session_prefix(ordered, run_id)
            out[run_id] = extract_columns(
                spans_by_run.get(run_id, []),
                columns,
                session_spans=session_spans,
            )
        return out

    def _get_sync(
        self,
        trace_id: str,
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> RunTrace | None:
        row = self._conn.execute(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata, "
            "started_at, duration_ms, outcome, truncated, decisions, "
            "invocation_id, invocation_scope, idempotency_key, "
            "resumed_question_id, asked_question_ids, resumed_question_ids "
            "FROM runs WHERE id = ?",
            (trace_id,),
        ).fetchone()
        if row is None:
            return None
        span_total = self._conn.execute(
            "SELECT COUNT(*) FROM spans WHERE run_id = ?", (trace_id,)
        ).fetchone()[0]
        span_sql = (
            "SELECT agent, event_type, event_artifact_type, latency_ms, error, started_at, "
            "reads, writes, relations, llm_calls, produces, tools, "
            "event_artifact_id, contract, operations, stage "
            "FROM spans WHERE run_id = ? ORDER BY id"
        )
        span_args: tuple[Any, ...] = (trace_id,)
        if span_limit is not None:
            span_sql += " LIMIT ? OFFSET ?"
            span_args = (trace_id, span_limit, span_offset)
        span_rows = self._conn.execute(span_sql, span_args).fetchall()
        spans = [span_from_row(row) for row in span_rows]
        annotation_rows = self._conn.execute(
            "SELECT rt.tag, rt.note, COALESCE(t.color, ''), rt.created_at, rt.updated_at "
            "FROM run_tags rt LEFT JOIN tags t ON t.name = rt.tag "
            "WHERE rt.run_id = ? ORDER BY rt.created_at",
            (trace_id,),
        ).fetchall()
        annotations = [tag_assignment_from_row(row) for row in annotation_rows]
        return RunTrace(
            id=row[0],
            session_id=row[1],
            scope=row[2],
            parent_run_id=row[3],
            branch=row[4],
            metadata=json.loads(row[5] or "{}"),
            started_at=datetime.fromtimestamp(row[6], tz=UTC),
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

    def _sessions_sync(
        self, scope: str | None, q: str | None, limit: int, offset: int
    ) -> dict[str, Any]:
        """Sessions with aggregates: one row per non-empty `session_id`."""
        where = " WHERE session_id != ''"
        args: list[Any] = []
        if scope is not None:
            where += " AND scope = ?"
            args.append(scope)
        if q:
            where += " AND session_id LIKE ? ESCAPE '!'"
            args.append(like(q))
        total = self._conn.execute(
            f"SELECT COUNT(DISTINCT session_id) FROM runs{where}", tuple(args)
        ).fetchone()[0]
        rows = self._conn.execute(
            "SELECT session_id, COUNT(*) AS runs, "
            "COALESCE(SUM(duration_ms), 0), COALESCE(SUM(prompt_tokens), 0), "
            "COALESCE(SUM(completion_tokens), 0), MAX(started_at), MIN(started_at) "
            f"FROM runs{where} GROUP BY session_id "
            "ORDER BY MAX(started_at) DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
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

    # ---- annotation core --------------------------------------------------- #

    def _list_tags_sync(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT t.name, t.color, COUNT(rt.run_id) AS c, t.created_at "
            "FROM tags t LEFT JOIN run_tags rt ON rt.tag = t.name "
            "GROUP BY t.name, t.color, t.created_at "
            "ORDER BY c DESC, t.name ASC"
        ).fetchall()
        return [
            {"name": r[0], "color": r[1], "count": r[2], "created_at": iso(r[3])}
            for r in rows
        ]

    def _tag_runs_sync(
        self, run_ids: list[str], tag: str, note: str, color: str
    ) -> int:
        tag = tag.strip()
        if not tag or not run_ids:
            return 0
        # Only real runs are annotated, so a typo'd id can never seed the
        # vocabulary with a tag that matches nothing.
        existing = [
            run_id
            for run_id in run_ids
            if self._conn.execute(
                "SELECT 1 FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            is not None
        ]
        if not existing:
            return 0
        now = time.time()
        self._conn.execute(
            "INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO NOTHING",
            (tag, color, now),
        )
        count = 0
        for run_id in existing:
            cur = self._conn.execute(
                "INSERT INTO run_tags (run_id, tag, note, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, tag) DO UPDATE SET "
                "note = excluded.note, updated_at = excluded.updated_at",
                (run_id, tag, note, now, now),
            )
            count += cur.rowcount
        self._conn.commit()
        return count

    def _untag_runs_sync(self, run_ids: list[str], tag: str) -> int:
        if not run_ids:
            return 0
        placeholders = ",".join("?" for _ in run_ids)
        cur = self._conn.execute(
            f"DELETE FROM run_tags WHERE tag = ? AND run_id IN ({placeholders})",
            (tag, *run_ids),
        )
        self._conn.commit()
        return cur.rowcount

    def _rename_tag_sync(self, old: str, new: str) -> None:
        new = new.strip()
        if not new or old == new:
            return
        self._conn.execute(
            "INSERT INTO tags (name, color, created_at) "
            "SELECT ?, color, created_at FROM tags WHERE name = ? "
            "ON CONFLICT(name) DO NOTHING",
            (new, old),
        )
        self._conn.execute(
            "UPDATE OR REPLACE run_tags SET tag = ? WHERE tag = ?", (new, old)
        )
        self._conn.execute("DELETE FROM tags WHERE name = ?", (old,))
        self._conn.commit()

    def _set_tag_color_sync(self, name: str, color: str) -> None:
        self._conn.execute(
            "INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET color = excluded.color",
            (name, color, time.time()),
        )
        self._conn.commit()

    def _delete_tag_sync(self, name: str) -> None:
        self._conn.execute("DELETE FROM run_tags WHERE tag = ?", (name,))
        self._conn.execute("DELETE FROM tags WHERE name = ?", (name,))
        self._conn.commit()
