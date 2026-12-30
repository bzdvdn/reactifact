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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ._shared import (
    SORT_COLUMNS,
    artifact_occurrences,
    decisions_from_value,
    iso,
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
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any]: ...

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
    ) -> dict[str, Any] | None: ...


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
        # WAL keeps readers (the dashboard) from blocking the single trace
        # writer on a long-running box; one transaction per exported batch
        # already amortizes fsync/commit overhead.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._closed = False
        self._prune_exports = 0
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
                resumed_question_ids TEXT NOT NULL DEFAULT '[]',
                llm_calls_count INTEGER NOT NULL DEFAULT 0,
                tool_calls_count INTEGER NOT NULL DEFAULT 0,
                error_count INTEGER NOT NULL DEFAULT 0,
                max_span_ms REAL NOT NULL DEFAULT 0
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
            CREATE TABLE IF NOT EXISTS hitl_questions (
                scope TEXT NOT NULL DEFAULT '',
                session_id TEXT NOT NULL DEFAULT '',
                question_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT '',
                question TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '{}',
                resolution_schema TEXT NOT NULL DEFAULT '{}',
                answered INTEGER NOT NULL DEFAULT 0,
                asked_in_run_id TEXT NOT NULL DEFAULT '',
                asked_agent TEXT NOT NULL DEFAULT '',
                asked_outcome TEXT NOT NULL DEFAULT '',
                asked_at TEXT NOT NULL DEFAULT '',
                answered_in_run_id TEXT NOT NULL DEFAULT '',
                answered_run_ids TEXT NOT NULL DEFAULT '[]',
                answered_outcome TEXT NOT NULL DEFAULT '',
                answered_at TEXT NOT NULL DEFAULT '',
                answer_artifact_id TEXT NOT NULL DEFAULT '',
                resolution TEXT,
                resolution_data TEXT NOT NULL DEFAULT '{}',
                resolved_at TEXT,
                wait_ms REAL,
                expires_at TEXT NOT NULL DEFAULT '',
                requested_by TEXT NOT NULL DEFAULT '',
                requested_channel TEXT NOT NULL DEFAULT '',
                answered_by TEXT NOT NULL DEFAULT '',
                answer_channel TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (scope, session_id, question_id)
            );
            CREATE TABLE IF NOT EXISTS trace_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            );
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
            );
            CREATE INDEX IF NOT EXISTS idx_spans_run ON spans(run_id);
            CREATE INDEX IF NOT EXISTS idx_run_tags_tag ON run_tags(tag);
            CREATE INDEX IF NOT EXISTS idx_run_tags_run ON run_tags(run_id);
            CREATE INDEX IF NOT EXISTS idx_hitl_asked ON hitl_questions(asked_at DESC);
            CREATE INDEX IF NOT EXISTS idx_hitl_session ON hitl_questions(session_id);
            CREATE INDEX IF NOT EXISTS idx_quarantine_status
                ON quarantine_items(disposition, asked_at DESC);
            CREATE INDEX IF NOT EXISTS idx_quarantine_owner ON quarantine_items(owner);
            CREATE INDEX IF NOT EXISTS idx_quarantine_session
                ON quarantine_items(session_id);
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
        added_rollups = False
        for column, ddl in (
            (
                "llm_calls_count",
                "llm_calls_count INTEGER NOT NULL DEFAULT 0",
            ),
            (
                "tool_calls_count",
                "tool_calls_count INTEGER NOT NULL DEFAULT 0",
            ),
            ("error_count", "error_count INTEGER NOT NULL DEFAULT 0"),
            ("max_span_ms", "max_span_ms REAL NOT NULL DEFAULT 0"),
        ):
            if column not in run_cols:
                self._conn.execute(f"ALTER TABLE runs ADD COLUMN {ddl}")
                added_rollups = True
        if added_rollups:
            self._backfill_rollups_sync()
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_runs_scope_started "
            "ON runs(scope, started_at DESC)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_runs_started "
            "ON runs(started_at DESC, id DESC)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_runs_scope_started_id "
            "ON runs(scope, started_at DESC, id DESC)"
        )
        self._conn.commit()
        # Do not scan/replay existing runs in the constructor: large trace DBs
        # would pay the HITL backfill cost on every app start. Mark an empty DB
        # as already backfilled; populated legacy DBs backfill lazily on the
        # first `hitl_questions()` query.
        done = self._conn.execute(
            "SELECT value FROM trace_meta WHERE key = 'hitl_backfilled'"
        ).fetchone()
        if done is None:
            count = self._conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            if not count:
                for key in ("hitl_backfilled", "quarantine_backfilled"):
                    self._conn.execute(
                        "INSERT INTO trace_meta (key, value) "
                        "VALUES (?, '1') ON CONFLICT(key) DO NOTHING",
                        (key,),
                    )
                self._conn.commit()

    # ---- async public API (bridged to the sync core) ----------------------- #

    async def export(self, trace: RunTrace) -> None:
        await asyncio.to_thread(self._export_sync, trace)

    async def export_many(self, traces: Sequence[RunTrace]) -> None:
        """Commit a batch of finished traces in one SQLite transaction."""
        items = list(traces)
        if not items:
            return
        await asyncio.to_thread(self._export_many_sync, items)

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
            agent,
            has_errors,
            min_duration_ms,
            max_duration_ms,
            min_tokens,
            max_tokens,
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

    async def get_many(
        self,
        trace_ids: Sequence[str],
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> list[RunTrace]:
        """Bulk variant of `get` (the SQLite core runs all lookups in one task)."""
        ids = list(dict.fromkeys(trace_ids))
        if not ids:
            return []
        return await asyncio.to_thread(
            self._get_many_sync, ids, span_limit=span_limit, span_offset=span_offset
        )

    async def field_values(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]:
        return await asyncio.to_thread(self._field_values_for_run_sync, run_id, columns)

    async def artifact_runs(
        self,
        artifact_id: str,
        *,
        scope: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Runs that read/wrote/triggered/related one artifact, with occurrences."""
        return await asyncio.to_thread(
            self._artifact_runs_sync, artifact_id, scope, limit, offset
        )

    async def sessions(
        self,
        *,
        scope: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._sessions_sync, scope, q, limit, offset)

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
        """Question-centric HITL ledger query."""
        return await asyncio.to_thread(
            self._hitl_questions_sync,
            scope,
            session_id,
            status,
            kind,
            q,
            agent,
            requested_by,
            answered_by,
            min_wait_ms,
            sort,
            order,
            limit,
            offset,
        )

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
        """Reviewer queue of projected quarantine markers."""
        return await asyncio.to_thread(
            self._quarantine_queue_sync,
            scope,
            session_id,
            status,
            owner,
            q,
            min_age_ms,
            sort,
            order,
            limit,
            offset,
        )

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
        """Record the dashboard/CLI disposition for one projected marker."""
        return await asyncio.to_thread(
            self._record_quarantine_disposition_sync,
            marker_id,
            disposition=disposition,
            actor=actor,
            reason=reason,
            note=note,
            scope=scope,
            session_id=session_id,
        )

    async def delete_run(self, trace_id: str) -> bool:
        """Deletes one run and its spans/tags; returns whether it existed."""
        return await asyncio.to_thread(self._delete_run_sync, trace_id)

    async def delete_runs(self, run_ids: list[str]) -> int:
        """Deletes a batch of runs (and their spans/tags); returns removed."""
        return await asyncio.to_thread(self._delete_runs_sync, run_ids)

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
        self._export_many_sync([trace])

    def _export_many_sync(self, traces: Sequence[RunTrace]) -> None:
        if not traces:
            return
        try:
            for trace in traces:
                self._export_one_sync(trace)
            # Insert and retention commit together: a prune failure rolls the
            # batch back instead of leaving it stored with retention unapplied.
            # Retention is amortized: scanning/pruning on every single export
            # is measurable overhead when traces are always on; small limits
            # still prune immediately, larger ones every ~max_runs/4 exports.
            if self._prune_due():
                self._prune_sync(commit=False)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _export_one_sync(self, trace: RunTrace) -> None:
        self._conn.execute(
            "INSERT INTO runs (id, session_id, scope, parent_run_id, branch, "
            "metadata, started_at, duration_ms, outcome, prompt_tokens, "
            "completion_tokens, truncated, decisions, invocation_id, "
            "invocation_scope, idempotency_key, resumed_question_id, "
            "asked_question_ids, resumed_question_ids, llm_calls_count, "
            "tool_calls_count, error_count, max_span_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?)",
            run_insert_values(trace, timestamp=lambda moment: moment.timestamp()),
        )
        if trace.spans:
            self._conn.executemany(
                "INSERT INTO spans (run_id, agent, event_type, event_artifact_type, "
                "latency_ms, error, started_at, reads, writes, relations, llm_calls, "
                "produces, tools, event_artifact_id, contract, operations, stage) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    span_insert_values(
                        trace.id,
                        span,
                        timestamp=lambda moment: moment.timestamp(),
                        jsonify=json.dumps,
                    )
                    for span in trace.spans
                ],
            )
        self._update_hitl_sync(trace)
        self._update_quarantine_sync(trace)

    def _backfill_rollups_sync(self) -> None:
        """Populate rollup columns for runs stored before they existed."""
        self._conn.execute(
            "UPDATE runs SET "
            "error_count = (SELECT COUNT(*) FROM spans WHERE spans.run_id = runs.id "
            "AND COALESCE(spans.error, '') != ''), "
            "max_span_ms = COALESCE((SELECT MAX(latency_ms) FROM spans "
            "WHERE spans.run_id = runs.id), 0), "
            "llm_calls_count = COALESCE((SELECT SUM("
            "CASE WHEN json_valid(llm_calls) THEN json_array_length(llm_calls) "
            "ELSE 0 END) FROM spans WHERE spans.run_id = runs.id), 0), "
            "tool_calls_count = COALESCE((SELECT SUM("
            "CASE WHEN json_valid(tools) THEN json_array_length(tools) "
            "ELSE 0 END) FROM spans WHERE spans.run_id = runs.id), 0)"
        )
        self._conn.commit()

    _HITL_COLUMNS = HITL_COLUMNS

    def _hitl_apply_sync(self, patch: dict[str, Any]) -> None:
        scope = str(patch.get("scope") or "")
        session_id = str(patch.get("session_id") or "")
        qid = str(patch.get("question_id") or "")
        if not qid:
            return
        existing_row = self._conn.execute(
            "SELECT "
            + ", ".join(self._HITL_COLUMNS)
            + " FROM hitl_questions WHERE scope = ? AND session_id = ? "
            "AND question_id = ?",
            (scope, session_id, qid),
        ).fetchone()
        existing = (
            dict(zip(self._HITL_COLUMNS, existing_row, strict=False))
            if existing_row is not None
            else None
        )
        merged = merge_hitl_row(existing, patch)
        if merged is None:
            return
        values = hitl_row_for_update(merged)
        values["notes"] = json.dumps(values["notes"], ensure_ascii=False)
        values["resolution_schema"] = json.dumps(
            values["resolution_schema"], ensure_ascii=False
        )
        values["resolution_data"] = json.dumps(
            values["resolution_data"], ensure_ascii=False
        )
        values["answered_run_ids"] = json.dumps(values["answered_run_ids"])
        if existing is None:
            self._conn.execute(
                f"INSERT INTO hitl_questions ({', '.join(self._HITL_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in self._HITL_COLUMNS)})",
                tuple(values[column] for column in self._HITL_COLUMNS),
            )
        else:
            updates = [
                column
                for column in self._HITL_COLUMNS
                if column
                not in (
                    "scope",
                    "session_id",
                    "question_id",
                )
            ]
            self._conn.execute(
                "UPDATE hitl_questions SET "
                + ", ".join(f"{column} = ?" for column in updates)
                + " WHERE scope = ? AND session_id = ? AND question_id = ?",
                (
                    *(values[column] for column in updates),
                    scope,
                    session_id,
                    qid,
                ),
            )

    def _update_hitl_sync(self, trace: RunTrace) -> None:
        for patch in hitl_patch_for_run(trace):
            self._hitl_apply_sync(patch)

    _QUARANTINE_COLUMNS = QUARANTINE_COLUMNS

    def _quarantine_apply_sync(self, patch: dict[str, Any]) -> None:
        scope = str(patch.get("scope") or "")
        session_id = str(patch.get("session_id") or "")
        marker_id = str(patch.get("marker_id") or "")
        if not marker_id:
            return
        existing_row = self._conn.execute(
            "SELECT "
            + ", ".join(self._QUARANTINE_COLUMNS)
            + " FROM quarantine_items WHERE scope = ? AND session_id = ? "
            "AND marker_id = ?",
            (scope, session_id, marker_id),
        ).fetchone()
        existing = (
            dict(zip(self._QUARANTINE_COLUMNS, existing_row, strict=False))
            if existing_row is not None
            else None
        )
        merged = merge_quarantine_row(existing, patch)
        if merged is None:
            return
        values = quarantine_row_for_update(merged)
        if existing is None:
            self._conn.execute(
                f"INSERT INTO quarantine_items ({', '.join(self._QUARANTINE_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in self._QUARANTINE_COLUMNS)})",
                tuple(values[column] for column in self._QUARANTINE_COLUMNS),
            )
        else:
            updates = [
                column
                for column in self._QUARANTINE_COLUMNS
                if column not in ("scope", "session_id", "marker_id")
            ]
            self._conn.execute(
                "UPDATE quarantine_items SET "
                + ", ".join(f"{column} = ?" for column in updates)
                + " WHERE scope = ? AND session_id = ? AND marker_id = ?",
                (
                    *(values[column] for column in updates),
                    scope,
                    session_id,
                    marker_id,
                ),
            )

    def _update_quarantine_sync(self, trace: RunTrace) -> None:
        for patch in quarantine_patch_for_run(trace):
            self._quarantine_apply_sync(patch)

    def _backfill_quarantine_sync(self) -> None:
        done = self._conn.execute(
            "SELECT value FROM trace_meta WHERE key = 'quarantine_backfilled'"
        ).fetchone()
        if done is not None:
            return
        run_ids = [
            row[0]
            for row in self._conn.execute(
                "SELECT id FROM runs ORDER BY started_at ASC, id ASC"
            ).fetchall()
        ]
        for run_id in run_ids:
            trace = self._get_sync(run_id, span_limit=None)
            if trace is not None:
                self._update_quarantine_sync(trace)
        self._conn.execute(
            "INSERT INTO trace_meta (key, value) "
            "VALUES ('quarantine_backfilled', '1') ON CONFLICT(key) DO NOTHING"
        )
        self._conn.commit()

    def _quarantine_queue_sync(
        self,
        scope: str | None,
        session_id: str | None,
        status: str | None,
        owner: str | None,
        q: str | None,
        min_age_ms: float | None,
        sort: str,
        order: str,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self._backfill_quarantine_sync()
        now = datetime.now(UTC)
        where: list[str] = []
        args: list[Any] = []
        if scope is not None:
            where.append("scope = ?")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = ?")
            args.append(session_id)
        if status == "unresolved":
            where.append("disposition = ''")
        elif status == "resolved":
            where.append("disposition != ''")
        elif status in QUARANTINE_DISPOSITIONS:
            where.append("disposition = ?")
            args.append(status)
        if owner is not None:
            where.append("owner = ?")
            args.append(owner)
        if min_age_ms is not None:
            cutoff = iso(now - timedelta(milliseconds=min_age_ms))
            where.append("asked_at != '' AND asked_at <= ?")
            args.append(cutoff)
        if q:
            pattern = like(q)
            where.append(
                "("
                "marker_id LIKE ? ESCAPE '!' OR expectation_id LIKE ? ESCAPE '!' OR "
                "artifact_id LIKE ? ESCAPE '!' OR artifact_type LIKE ? ESCAPE '!' OR "
                "reason LIKE ? ESCAPE '!' OR owner LIKE ? ESCAPE '!' OR "
                "session_id LIKE ? ESCAPE '!' OR asked_agent LIKE ? ESCAPE '!' OR "
                "asked_in_run_id LIKE ? ESCAPE '!' OR disposition_actor LIKE ? ESCAPE '!' OR "
                "disposition_reason LIKE ? ESCAPE '!'"
                ")"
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
        stats_row = self._conn.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN disposition = '' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN disposition != '' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN disposition = 'acknowledged' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN disposition = 'compensated' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN disposition = 'released' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN disposition = 'expired' THEN 1 ELSE 0 END), 0), "
            "COUNT(DISTINCT session_id) "
            f"FROM quarantine_items{where_sql}",
            tuple(args),
        ).fetchone()
        rows = self._conn.execute(
            "SELECT "
            + ", ".join(self._QUARANTINE_COLUMNS)
            + f" FROM quarantine_items{where_sql} "
            f"ORDER BY {sort_col} {direction}, marker_id ASC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        items = [
            decode_quarantine_row(
                dict(zip(self._QUARANTINE_COLUMNS, row, strict=False)), now=now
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

    def _record_quarantine_disposition_sync(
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
        self._backfill_quarantine_sync()
        where = ["marker_id = ?"]
        args: list[Any] = [marker_id]
        if scope is not None:
            where.append("scope = ?")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = ?")
            args.append(session_id)
        where_sql = " AND ".join(where)
        rows = self._conn.execute(
            "SELECT "
            + ", ".join(self._QUARANTINE_COLUMNS)
            + f" FROM quarantine_items WHERE {where_sql} "
            "ORDER BY scope ASC, session_id ASC",
            tuple(args),
        ).fetchall()
        if not rows:
            return None
        now = datetime.now(UTC)
        now_iso = iso(now)
        self._conn.execute(
            "UPDATE quarantine_items SET disposition = ?, disposition_actor = ?, "
            "disposition_reason = ?, disposition_note = ?, disposed_at = ?, "
            f"updated_at = ? WHERE {where_sql}",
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
        self._conn.commit()
        merged = dict(zip(self._QUARANTINE_COLUMNS, rows[0], strict=False))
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

    def _backfill_hitl_sync(self) -> None:
        done = self._conn.execute(
            "SELECT value FROM trace_meta WHERE key = 'hitl_backfilled'"
        ).fetchone()
        if done is not None:
            return
        run_ids = [
            row[0]
            for row in self._conn.execute(
                "SELECT id FROM runs ORDER BY started_at ASC, id ASC"
            ).fetchall()
        ]
        for run_id in run_ids:
            trace = self._get_sync(run_id, span_limit=None)
            if trace is not None:
                self._update_hitl_sync(trace)
        self._conn.execute(
            "INSERT INTO trace_meta (key, value) VALUES ('hitl_backfilled', '1') "
            "ON CONFLICT(key) DO NOTHING"
        )
        self._conn.commit()

    def _hitl_questions_sync(
        self,
        scope: str | None,
        session_id: str | None,
        status: str | None,
        kind: str | None,
        q: str | None,
        agent: str | None,
        requested_by: str | None,
        answered_by: str | None,
        min_wait_ms: float | None,
        sort: str,
        order: str,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        self._backfill_hitl_sync()
        now = datetime.now(UTC)
        now_iso = iso(now)
        where: list[str] = []
        args: list[Any] = []
        if scope is not None:
            where.append("scope = ?")
            args.append(scope)
        if session_id is not None:
            where.append("session_id = ?")
            args.append(session_id)
        if status == "answered":
            where.append("answered = 1")
        elif status == "waiting":
            where.append("answered = 0 AND (expires_at = '' OR expires_at > ?)")
            args.append(now_iso)
        elif status == "expired":
            where.append("answered = 0 AND expires_at != '' AND expires_at <= ?")
            args.append(now_iso)
        if kind is not None:
            where.append("kind = ?")
            args.append(kind)
        if agent is not None:
            where.append("asked_agent = ?")
            args.append(agent)
        if requested_by is not None:
            where.append("requested_by = ?")
            args.append(requested_by)
        if answered_by is not None:
            where.append("answered_by = ?")
            args.append(answered_by)
        if min_wait_ms is not None:
            cutoff = iso(now - timedelta(milliseconds=min_wait_ms))
            where.append(
                "((answered = 1 AND COALESCE(wait_ms, 0) >= ?) OR "
                "(answered = 0 AND asked_at != '' AND asked_at <= ?))"
            )
            args.extend([min_wait_ms, cutoff])
        if q:
            pattern = like(q)
            where.append(
                "("
                "question LIKE ? ESCAPE '!' OR resolution LIKE ? ESCAPE '!' OR "
                "question_id LIKE ? ESCAPE '!' OR session_id LIKE ? ESCAPE '!' OR "
                "kind LIKE ? ESCAPE '!' OR asked_agent LIKE ? ESCAPE '!' OR "
                "requested_by LIKE ? ESCAPE '!' OR answered_by LIKE ? ESCAPE '!' OR "
                "asked_in_run_id LIKE ? ESCAPE '!' OR answered_in_run_id LIKE ? ESCAPE '!'"
                ")"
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
        stats_row = self._conn.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN answered = 0 AND (expires_at = '' OR expires_at > ?) "
            "THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN answered = 1 THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN answered = 0 AND expires_at != '' "
            "AND expires_at <= ? THEN 1 ELSE 0 END), 0), "
            "COUNT(DISTINCT session_id), "
            "AVG(CASE WHEN answered = 1 THEN wait_ms END) "
            f"FROM hitl_questions{where_sql}",
            (now_iso, now_iso, *args),
        ).fetchone()
        rows = self._conn.execute(
            "SELECT "
            + ", ".join(self._HITL_COLUMNS)
            + f" FROM hitl_questions{where_sql} "
            f"ORDER BY {sort_col} {direction}, question_id ASC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        items = [
            decode_hitl_row(dict(zip(self._HITL_COLUMNS, row, strict=False)), now=now)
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

    def _delete_runs_sync(self, run_ids: list[str]) -> int:
        ids = list(dict.fromkeys(str(item) for item in run_ids if item))
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        existing = [
            row[0]
            for row in self._conn.execute(
                f"SELECT id FROM runs WHERE id IN ({placeholders})", tuple(ids)
            ).fetchall()
        ]
        if not existing:
            return 0
        placeholders = ",".join("?" for _ in existing)
        self._conn.execute(
            f"DELETE FROM spans WHERE run_id IN ({placeholders})", tuple(existing)
        )
        self._conn.execute(
            f"DELETE FROM run_tags WHERE run_id IN ({placeholders})", tuple(existing)
        )
        self._conn.execute(
            f"DELETE FROM runs WHERE id IN ({placeholders})", tuple(existing)
        )
        self._conn.commit()
        return len(existing)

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
        self._conn.execute(
            "DELETE FROM hitl_questions WHERE session_id = ?", (session_id,)
        )
        self._conn.execute(
            "DELETE FROM quarantine_items WHERE session_id = ?", (session_id,)
        )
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

    def _prune_due(self) -> bool:
        """Amortizes automatic retention during exports.

        Explicit `prune()` always runs; inside `export()` we check retention
        after a bounded number of runs instead of sorting/deleting on every
        single turn (small policies stay tight for tests and tiny buffers).
        """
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

    def _unprotected_stale_sql(
        self, policy: RetentionPolicy, scope: str | None
    ) -> tuple[str, list[Any]]:
        parts: list[str] = []
        args: list[Any] = []
        if policy.max_runs is not None:
            inner = " WHERE scope = ?" if scope is not None else ""
            parts.append(
                "id IN (SELECT id FROM runs"
                + inner
                + " ORDER BY started_at DESC, id DESC LIMIT -1 OFFSET ?)"
            )
            if scope is not None:
                args.append(scope)
            args.append(policy.max_runs)
        cutoff = policy.cutoff()
        if cutoff is not None:
            condition = "started_at < ?"
            if scope is not None:
                condition += " AND scope = ?"
            parts.append(condition)
            args.append(cutoff.timestamp())
            if scope is not None:
                args.append(scope)
        return " OR ".join(f"({part})" for part in parts), args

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
        if not policy.keep_failed and not policy.keep_tags:
            cond, cond_args = self._unprotected_stale_sql(policy, scope)
            count = int(
                self._conn.execute(
                    f"SELECT COUNT(*) FROM runs WHERE {cond}", tuple(cond_args)
                ).fetchone()[0]
                or 0
            )
            if dry_run or not count:
                return count
            self._conn.execute(
                f"DELETE FROM spans WHERE run_id IN (SELECT id FROM runs WHERE {cond})",
                tuple(cond_args),
            )
            self._conn.execute(
                f"DELETE FROM run_tags WHERE run_id IN "
                f"(SELECT id FROM runs WHERE {cond})",
                tuple(cond_args),
            )
            cur = self._conn.execute(f"DELETE FROM runs WHERE {cond}", tuple(cond_args))
            if commit:
                self._conn.commit()
            return int(cur.rowcount) if cur.rowcount >= 0 else count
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
        if agent is not None:
            where.append(
                "EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id "
                "AND s.agent = ?)"
            )
            args.append(agent)
        if has_errors is not None:
            error_clause = (
                "(error_count > 0 OR (outcome != 'completed' AND outcome != ''))"
            )
            where.append(error_clause if has_errors else f"NOT {error_clause}")
        if min_duration_ms is not None:
            where.append("duration_ms >= ?")
            args.append(min_duration_ms)
        if max_duration_ms is not None:
            where.append("duration_ms <= ?")
            args.append(max_duration_ms)
        if min_tokens is not None:
            where.append("(prompt_tokens + completion_tokens) >= ?")
            args.append(min_tokens)
        if max_tokens is not None:
            where.append("(prompt_tokens + completion_tokens) <= ?")
            args.append(max_tokens)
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
        agent: str | None,
        has_errors: bool | None,
        min_duration_ms: float | None,
        max_duration_ms: float | None,
        min_tokens: int | None,
        max_tokens: int | None,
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

        totals = self._conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(duration_ms), 0), "
            f"COALESCE(SUM(prompt_tokens), 0), COALESCE(SUM(completion_tokens), 0), "
            f"COALESCE(SUM(CASE WHEN error_count > 0 OR "
            f"(outcome != 'completed' AND outcome != '') THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(llm_calls_count), 0), "
            f"COALESCE(SUM(tool_calls_count), 0) "
            f"FROM runs{where_sql}",
            tuple(args),
        ).fetchone()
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
        rows = self._conn.execute(
            f"SELECT id, session_id, scope, parent_run_id, branch, metadata, "
            f"started_at, duration_ms, outcome, prompt_tokens, completion_tokens, "
            f"(SELECT COUNT(*) FROM spans WHERE run_id = runs.id) AS spans_count, "
            f"resumed_question_id, asked_question_ids, resumed_question_ids, "
            f"llm_calls_count, tool_calls_count, error_count, max_span_ms "
            f"FROM runs{where_sql} ORDER BY {sort_col} {direction}, "
            "rowid ASC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        run_ids = [row[0] for row in rows]
        tags_by_run = self._tags_by_run(run_ids)
        fields_by_run: dict[str, dict[str, str]] = {}
        if columns:
            run_meta = {
                row[0]: ColumnRun(
                    id=row[0],
                    session_id=row[1],
                    started_at=datetime.fromtimestamp(row[6], tz=UTC),
                    outcome=str(row[8] or ""),
                    asked_question_ids=tuple(string_list(row[13]))
                    if len(row) > 13
                    else (),
                    resumed_question_ids=self._resumed_ids(
                        string_list(row[14]) if len(row) > 14 else [],
                        str(row[12] or "") if len(row) > 12 else "",
                    ),
                )
                for row in rows
            }
            fields_by_run = self._field_values(
                run_ids,
                {row[0]: row[1] for row in rows},
                columns,
                run_meta=run_meta,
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
                "llm_calls": row[15] if len(row) > 15 else 0,
                "tool_calls": row[16] if len(row) > 16 else 0,
                "error_count": row[17] if len(row) > 17 else 0,
                "max_span_ms": round(row[18], 1) if len(row) > 18 else 0.0,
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

    @staticmethod
    def _resumed_ids(resumed: list[str], compat: str = "") -> tuple[str, ...]:
        values = list(resumed)
        if compat and compat not in values:
            values.append(compat)
        return tuple(values)

    def _run_span_artifacts(
        self, run_ids: list[str], *, limit: int | None = None
    ) -> dict[str, list[SpanArtifacts]]:
        spans_by_run: dict[str, list[SpanArtifacts]] = {}
        for run_id in run_ids:
            sql = (
                "SELECT agent, reads, writes, event_artifact_id, "
                "event_artifact_type, relations FROM spans "
                "WHERE run_id = ? ORDER BY id"
            )
            args: tuple[Any, ...] = (run_id,)
            if limit is not None:
                sql += " LIMIT ?"
                args = (run_id, limit)
            for (
                agent,
                reads,
                writes,
                event_artifact_id,
                event_artifact_type,
                relations,
            ) in self._conn.execute(sql, args).fetchall():
                spans_by_run.setdefault(run_id, []).append(
                    SpanArtifacts(
                        agent=agent,
                        reads=[ArtifactRef(**d) for d in json.loads(reads)],
                        writes=[ArtifactRef(**d) for d in json.loads(writes)],
                        event_artifact_id=str(event_artifact_id or ""),
                        event_artifact_type=str(event_artifact_type or ""),
                        relations=[
                            RelationRef(**d) for d in json.loads(relations or "[]")
                        ],
                    )
                )
        return spans_by_run

    def _session_column_runs(
        self, session_ids: list[str]
    ) -> dict[str, list[tuple[ColumnRun, list[SpanArtifacts]]]]:
        """Per session, runs in chronological order with metadata + spans."""
        if not session_ids:
            return {}
        placeholders = ",".join("?" for _ in session_ids)
        rows = self._conn.execute(
            "SELECT id, session_id, started_at, outcome, asked_question_ids, "
            "resumed_question_ids, resumed_question_id FROM runs "
            f"WHERE session_id IN ({placeholders}) "
            "ORDER BY session_id ASC, started_at ASC, id ASC",
            tuple(session_ids),
        ).fetchall()
        selected: list[ColumnRun] = []
        grouped: dict[str, list[ColumnRun]] = {}
        for row in rows:
            meta = ColumnRun(
                id=row[0],
                session_id=row[1],
                started_at=datetime.fromtimestamp(row[2], tz=UTC),
                outcome=str(row[3] or ""),
                asked_question_ids=tuple(string_list(row[4] or "[]")),
                resumed_question_ids=self._resumed_ids(
                    string_list(row[5] or "[]"), str(row[6] or "")
                ),
            )
            grouped.setdefault(meta.session_id, []).append(meta)
        for ordered in grouped.values():
            if len(ordered) > self.max_session_runs:
                half = max(1, self.max_session_runs // 2)
                ordered = ordered[:half] + ordered[-half:]
            selected.extend(ordered)
        spans_by_run = self._run_span_artifacts(
            [meta.id for meta in selected], limit=self.column_scan_limit
        )
        by_id = {meta.id: meta for meta in selected}
        out: dict[str, list[tuple[ColumnRun, list[SpanArtifacts]]]] = {}
        for sid, ordered in grouped.items():
            if len(ordered) > self.max_session_runs:
                half = max(1, self.max_session_runs // 2)
                ordered = ordered[:half] + ordered[-half:]
            out[sid] = [
                (by_id[meta.id], spans_by_run.get(meta.id, []))
                for meta in ordered
                if meta.id in by_id
            ]
        return out

    @staticmethod
    def _session_prefix(
        ordered: list[tuple[ColumnRun, list[SpanArtifacts]]], run_id: str
    ) -> list[SpanArtifacts]:
        """Every span of the session up to and including `run_id`."""
        out: list[SpanArtifacts] = []
        for meta, spans in ordered:
            out.extend(spans)
            if meta.id == run_id:
                break
        return out

    def _field_values_for_run_sync(
        self, run_id: str, columns: Sequence[TraceColumn]
    ) -> dict[str, str]:
        row = self._conn.execute(
            "SELECT session_id, id, started_at, outcome, asked_question_ids, "
            "resumed_question_ids, resumed_question_id FROM runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return {}
        meta = ColumnRun(
            id=run_id,
            session_id=row[0],
            started_at=datetime.fromtimestamp(row[2], tz=UTC),
            outcome=str(row[3] or ""),
            asked_question_ids=tuple(string_list(row[4] or "[]")),
            resumed_question_ids=self._resumed_ids(
                string_list(row[5] or "[]"), str(row[6] or "")
            ),
        )
        return self._field_values(
            [run_id],
            {run_id: row[0]},
            columns,
            run_meta={run_id: meta},
        ).get(run_id, {})

    def _field_values(
        self,
        run_ids: list[str],
        run_sessions: dict[str, str],
        columns: Sequence[TraceColumn],
        *,
        run_meta: dict[str, ColumnRun] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Computes the configured artifact/timeline columns per run."""
        if not run_ids:
            return {}
        spans_by_run = self._run_span_artifacts(run_ids, limit=self.column_scan_limit)
        needs_session = any(column.scope == "session" for column in columns)
        follows: set[Follow] = {
            column.effective_follow() or "resumed_question"
            for column in columns
            if column.scope == "related_run"
        }
        needs_related = bool(follows)
        needs_timeline = any(column.source == "timeline" for column in columns)
        session_data: dict[str, list[tuple[ColumnRun, list[SpanArtifacts]]]] = {}
        if needs_session or needs_related or needs_timeline:
            sessions = sorted({sid for sid in run_sessions.values() if sid})
            session_data = self._session_column_runs(sessions)
            if run_meta:
                for run_id, meta in run_meta.items():
                    sid = meta.session_id
                    if not sid:
                        continue
                    entries = session_data.setdefault(sid, [])
                    if not any(item[0].id == run_id for item in entries):
                        entries.append((meta, spans_by_run.get(run_id, [])))
        timeline_cache: dict[str, dict[str, dict[str, str | None]]] = {}
        if needs_timeline:
            for sid, entries in session_data.items():
                if not entries:
                    continue
                runs = [meta for meta, _ in entries]
                by_run = {meta.id: spans for meta, spans in entries}
                timeline_cache[sid] = timeline_values_by_run(runs, by_run)
        out: dict[str, dict[str, str]] = {}
        for run_id in run_ids:
            sid = run_sessions.get(run_id, "")
            entries = session_data.get(sid, [])
            session_spans: list[SpanArtifacts] | None = None
            if needs_session and entries:
                session_spans = self._session_prefix(entries, run_id)
            related_spans: dict[str, list[SpanArtifacts] | None] | None = None
            if needs_related and entries:
                runs = [meta for meta, _ in entries]
                by_run = {meta.id: spans for meta, spans in entries}
                related_spans = {
                    follow: related_spans_for_run(run_id, runs, by_run, follow=follow)
                    for follow in follows
                }
            timeline_values = (
                timeline_cache.get(sid, {}).get(run_id) if needs_timeline else None
            )
            out[run_id] = extract_columns(
                spans_by_run.get(run_id, []),
                columns,
                session_spans=session_spans,
                related_spans=related_spans,
                timeline_values=timeline_values,
            )
        return out

    def _get_many_sync(
        self,
        trace_ids: Sequence[str],
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> list[RunTrace]:
        out: list[RunTrace] = []
        for trace_id in trace_ids:
            trace = self._get_sync(
                trace_id, span_limit=span_limit, span_offset=span_offset
            )
            if trace is not None:
                out.append(trace)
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

    def _artifact_runs_sync(
        self,
        artifact_id: str,
        scope: str | None,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        where = [
            "(EXISTS (SELECT 1 FROM spans s WHERE s.run_id = runs.id AND ("
            "s.event_artifact_id = ? OR "
            "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(s.reads) "
            "THEN s.reads ELSE '[]' END) j WHERE "
            "json_extract(j.value, '$.artifact_id') = ?) OR "
            "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(s.writes) "
            "THEN s.writes ELSE '[]' END) j WHERE "
            "json_extract(j.value, '$.artifact_id') = ?) OR "
            "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(s.relations) "
            "THEN s.relations ELSE '[]' END) j WHERE "
            "json_extract(j.value, '$.source_id') = ? OR "
            "json_extract(j.value, '$.target_id') = ?)"
            ")) OR EXISTS (SELECT 1 FROM json_each(CASE WHEN "
            "json_valid(runs.asked_question_ids) THEN runs.asked_question_ids "
            "ELSE '[]' END) j WHERE j.value = ?) OR EXISTS (SELECT 1 FROM "
            "json_each(CASE WHEN json_valid(runs.resumed_question_ids) THEN "
            "runs.resumed_question_ids ELSE '[]' END) j WHERE j.value = ?))"
        ]
        args: list[Any] = [artifact_id] * 7
        if scope is not None:
            where.append("runs.scope = ?")
            args.append(scope)
        where_sql = " WHERE " + " AND ".join(where)
        total = self._conn.execute(
            f"SELECT COUNT(*) FROM runs{where_sql}", tuple(args)
        ).fetchone()[0]
        rows = self._conn.execute(
            "SELECT id, session_id, scope, parent_run_id, branch, metadata, "
            "started_at, duration_ms, outcome, prompt_tokens, completion_tokens, "
            "asked_question_ids, resumed_question_ids "
            f"FROM runs{where_sql} ORDER BY started_at DESC, rowid ASC "
            "LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        run_ids = [row[0] for row in rows]
        spans_by_run: dict[str, list[tuple[Any, ...]]] = {}
        if run_ids:
            placeholders = ",".join("?" for _ in run_ids)
            for span_row in self._conn.execute(
                "SELECT run_id, agent, reads, writes, relations, "
                "event_artifact_id, event_artifact_type FROM spans "
                f"WHERE run_id IN ({placeholders}) ORDER BY run_id, id",
                tuple(run_ids),
            ).fetchall():
                spans_by_run.setdefault(span_row[0], []).append(span_row[1:])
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
                    "metadata": json.loads(row[5] or "{}"),
                    "started_at": row[6],
                    "duration_ms": round(row[7], 1),
                    "outcome": row[8],
                    "prompt_tokens": row[9],
                    "completion_tokens": row[10],
                    "occurrences": occurrences,
                }
            )
        return {"artifact_id": artifact_id, "items": items, "total": int(total)}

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
