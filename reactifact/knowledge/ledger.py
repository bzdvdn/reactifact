"""Job ledger — one row per knowledge ingest job, SQLite by default, Postgres optional.

The ledger is the framework's *claim* mechanism and the operator's view of
ingestion: it prevents two runs of the same source at once (a partial unique
index over queued/running rows), records attempts and heartbeats, and keeps the
`IngestReport` for the status page. It owns no scheduling and no queue; Celery,
Dramatiq, cron and Kubernetes call into it through `run_specs`.

Backends:

- `SqliteJobLedger` — zero-config, the default for `reactifact knowledge sync`;
- `PostgresJobLedger` — the shared ledger for a worker fleet (``pg`` extra);
- `NullLedger` — no history and no dedupe (tests, one-off runs).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from .._pg_schema import (
    DEFAULT_PG_SCHEMA,
    prepare_pg_schema,
    qualify_pg_sql,
    validate_pg_schema,
)
from .models import IngestStatus

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS knowledge_jobs (
        id               TEXT PRIMARY KEY,
        source_id        TEXT NOT NULL,
        status           TEXT NOT NULL,
        attempt          INTEGER NOT NULL DEFAULT 0,
        enqueued_at      TEXT NOT NULL,
        started_at       TEXT,
        finished_at      TEXT,
        heartbeat_at     TEXT,
        worker           TEXT NOT NULL DEFAULT '',
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        error            TEXT,
        error_kind       TEXT,
        stats            TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS knowledge_one_active
        ON knowledge_jobs(source_id)
        WHERE status IN ('queued', 'running')
    """,
    """
    CREATE INDEX IF NOT EXISTS knowledge_jobs_source
        ON knowledge_jobs(source_id, enqueued_at DESC)
    """,
)

_ACTIVE = ("queued", "running")


class JobStatus(StrEnum):
    """Ledger lifecycle. Distinct from `IngestStatus`, which describes a run."""

    QUEUED = "queued"
    RUNNING = "running"
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class IngestSpec:
    """A serializable instruction to run one knowledge source."""

    source_id: str
    incremental: bool = True
    state_path: str | None = None
    batch_size: int | None = None

    def run_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"incremental": self.incremental}
        if self.state_path is not None:
            kwargs["state_path"] = self.state_path
        if self.batch_size is not None:
            kwargs["batch_size"] = self.batch_size
        return kwargs

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> IngestSpec:
        return cls(
            source_id=str(value["source_id"]),
            incremental=bool(value.get("incremental", True)),
            state_path=value.get("state_path"),
            batch_size=value.get("batch_size"),
        )


@dataclass(frozen=True, slots=True)
class JobRecord:
    """One ledger row."""

    id: str
    source_id: str
    status: JobStatus
    attempt: int = 0
    enqueued_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    heartbeat_at: str | None = None
    worker: str = ""
    cancel_requested: bool = False
    error: str | None = None
    error_kind: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)


class JobLedger(Protocol):
    """Claim/dedupe and history for knowledge ingest jobs."""

    async def enqueue(self, spec: IngestSpec) -> JobRecord | None:
        """Create a queued job, or return None when one is already active."""
        ...

    async def claim(self, job_id: str, worker: str) -> JobRecord | None:
        """Move a queued job to running; None when another worker claimed it."""
        ...

    async def heartbeat(self, job_id: str) -> None: ...

    async def finish(self, job_id: str, report: Any) -> None: ...

    async def fail(self, job_id: str, error: str, kind: str) -> None: ...

    async def cancel(self, job_id: str) -> None: ...

    async def cancelled(self, job_id: str, reason: str = "cancelled") -> None: ...

    async def get(self, job_id: str) -> JobRecord | None: ...

    async def active(self, source_id: str) -> JobRecord | None: ...

    async def list(
        self,
        *,
        source_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]: ...


def _row_to_record(row: tuple[Any, ...]) -> JobRecord:
    (
        job_id,
        source_id,
        status,
        attempt,
        enqueued_at,
        started_at,
        finished_at,
        heartbeat_at,
        worker,
        cancel_requested,
        error,
        error_kind,
        stats,
    ) = row
    try:
        parsed_stats = json.loads(stats or "{}")
    except json.JSONDecodeError:
        parsed_stats = {}
    return JobRecord(
        id=str(job_id),
        source_id=str(source_id),
        status=JobStatus(status),
        attempt=int(attempt),
        enqueued_at=str(enqueued_at),
        started_at=started_at,
        finished_at=finished_at,
        heartbeat_at=heartbeat_at,
        worker=str(worker or ""),
        cancel_requested=bool(cancel_requested),
        error=error,
        error_kind=error_kind,
        stats=parsed_stats if isinstance(parsed_stats, dict) else {},
    )


class _SqlLedger:
    """Shared SQL over DB-API connections; subclasses supply connect/execute."""

    _placeholder = "?"

    def _connect(self) -> Any:  # pragma: no cover - backend specific
        raise NotImplementedError

    def _sql(self, sql: str) -> str:
        if self._placeholder == "?":
            return sql
        return sql.replace("?", self._placeholder)

    def _is_conflict(self, exc: BaseException) -> bool:
        return False

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(self._sql(sql), params)
                rowcount = cursor.rowcount
            finally:
                cursor.close()
            connection.commit()
            return int(rowcount)
        finally:
            connection.close()

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(self._sql(sql), params)
                return list(cursor.fetchall())
            finally:
                cursor.close()
        finally:
            connection.close()

    def _ensure_schema(self) -> None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                for statement in _SCHEMA:
                    cursor.execute(self._sql(statement))
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

    # ── sync core ─────────────────────────────────────────────────────────
    def _enqueue(self, spec: IngestSpec) -> JobRecord | None:
        job_id = uuid4().hex
        try:
            self._execute(
                "INSERT INTO knowledge_jobs (id, source_id, status, enqueued_at)"
                " VALUES (?, ?, ?, ?)",
                (job_id, spec.source_id, JobStatus.QUEUED.value, _now()),
            )
        except Exception as exc:  # noqa: BLE001 — unique conflict is expected
            if self._is_conflict(exc):
                return None
            raise
        return self._get(job_id)

    def _claim(self, job_id: str, worker: str) -> JobRecord | None:
        changed = self._execute(
            "UPDATE knowledge_jobs SET status = ?, attempt = attempt + 1,"
            " started_at = COALESCE(started_at, ?), heartbeat_at = ?, worker = ?"
            " WHERE id = ? AND status = ?",
            (
                JobStatus.RUNNING.value,
                _now(),
                _now(),
                worker,
                job_id,
                JobStatus.QUEUED.value,
            ),
        )
        return self._get(job_id) if changed else None

    def _heartbeat(self, job_id: str) -> None:
        self._execute(
            "UPDATE knowledge_jobs SET heartbeat_at = ? WHERE id = ?",
            (_now(), job_id),
        )

    def _finish(self, job_id: str, report: Any) -> None:
        status = getattr(report, "status", IngestStatus.OK)
        stats = asdict(report) if hasattr(report, "__dataclass_fields__") else {}
        self._execute(
            "UPDATE knowledge_jobs SET status = ?, finished_at = ?, stats = ?"
            " WHERE id = ?",
            (
                IngestStatus(status).value,
                _now(),
                json.dumps(stats, default=str, sort_keys=True),
                job_id,
            ),
        )

    def _fail(self, job_id: str, error: str, kind: str) -> None:
        self._execute(
            "UPDATE knowledge_jobs SET status = ?, finished_at = ?, error = ?,"
            " error_kind = ? WHERE id = ?",
            (JobStatus.FAILED.value, _now(), error, kind, job_id),
        )

    def _cancel(self, job_id: str) -> None:
        self._execute(
            "UPDATE knowledge_jobs SET cancel_requested = 1 WHERE id = ?", (job_id,)
        )

    def _cancelled(self, job_id: str, reason: str) -> None:
        self._execute(
            "UPDATE knowledge_jobs SET status = ?, finished_at = ?, error = ?,"
            " cancel_requested = 1 WHERE id = ?",
            (JobStatus.CANCELLED.value, _now(), reason, job_id),
        )

    def _get(self, job_id: str) -> JobRecord | None:
        rows = self._rows(
            "SELECT id, source_id, status, attempt, enqueued_at, started_at,"
            " finished_at, heartbeat_at, worker, cancel_requested, error,"
            " error_kind, stats FROM knowledge_jobs WHERE id = ?",
            (job_id,),
        )
        return _row_to_record(rows[0]) if rows else None

    def _active(self, source_id: str) -> JobRecord | None:
        rows = self._rows(
            "SELECT id, source_id, status, attempt, enqueued_at, started_at,"
            " finished_at, heartbeat_at, worker, cancel_requested, error,"
            " error_kind, stats FROM knowledge_jobs"
            " WHERE source_id = ? AND status IN (?, ?)"
            " ORDER BY enqueued_at DESC LIMIT 1",
            (source_id, *_ACTIVE),
        )
        return _row_to_record(rows[0]) if rows else None

    def _list(
        self, source_id: str | None, status: str | None, limit: int
    ) -> list[JobRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if source_id:
            clauses.append("source_id = ?")
            params.append(source_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._rows(
            "SELECT id, source_id, status, attempt, enqueued_at, started_at,"
            " finished_at, heartbeat_at, worker, cancel_requested, error,"
            f" error_kind, stats FROM knowledge_jobs{where}"
            " ORDER BY enqueued_at DESC LIMIT ?",
            (*params, max(1, limit)),
        )
        return [_row_to_record(row) for row in rows]

    # ── async facade ──────────────────────────────────────────────────────
    async def enqueue(self, spec: IngestSpec) -> JobRecord | None:
        return await asyncio.to_thread(self._enqueue, spec)

    async def claim(self, job_id: str, worker: str) -> JobRecord | None:
        return await asyncio.to_thread(self._claim, job_id, worker)

    async def heartbeat(self, job_id: str) -> None:
        await asyncio.to_thread(self._heartbeat, job_id)

    async def finish(self, job_id: str, report: Any) -> None:
        await asyncio.to_thread(self._finish, job_id, report)

    async def fail(self, job_id: str, error: str, kind: str) -> None:
        await asyncio.to_thread(self._fail, job_id, error, kind)

    async def cancel(self, job_id: str) -> None:
        await asyncio.to_thread(self._cancel, job_id)

    async def cancelled(self, job_id: str, reason: str = "cancelled") -> None:
        await asyncio.to_thread(self._cancelled, job_id, reason)

    async def get(self, job_id: str) -> JobRecord | None:
        return await asyncio.to_thread(self._get, job_id)

    async def active(self, source_id: str) -> JobRecord | None:
        return await asyncio.to_thread(self._active, source_id)

    async def list(
        self,
        *,
        source_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        return await asyncio.to_thread(self._list, source_id, status, limit)


class SqliteJobLedger(_SqlLedger):
    """Job ledger in one SQLite file (default ``.reactifact/knowledge/jobs.sqlite3``)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def _is_conflict(self, exc: BaseException) -> bool:
        return isinstance(exc, sqlite3.IntegrityError)


class PostgresJobLedger(_SqlLedger):
    """Job ledger in Postgres (``pg`` extra), shared by a worker fleet.

    Tables live in the ``reactifact`` schema by default (``schema=`` overrides;
    ``schema=None`` keeps the legacy unqualified/search_path behaviour).
    """

    _placeholder = "%s"

    def __init__(
        self,
        dsn: str,
        *,
        schema: str | None = DEFAULT_PG_SCHEMA,
    ) -> None:
        from .._extras import require_extra

        self._psycopg = require_extra("PostgresJobLedger", "psycopg", "pg")
        self.dsn = dsn
        self.schema = validate_pg_schema(schema)
        self._ensure_schema()

    def _connect(self) -> Any:
        return self._psycopg.connect(self.dsn)

    def _sql(self, sql: str) -> str:
        return qualify_pg_sql(super()._sql(sql), self.schema, ("knowledge_jobs",))

    def _ensure_schema(self) -> None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                prepare_pg_schema(
                    cursor,
                    schema=self.schema,
                    tables=("knowledge_jobs",),
                    legacy_tables=("knowledge_jobs",),
                )
                for statement in _SCHEMA:
                    cursor.execute(self._sql(statement))
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

    def _is_conflict(self, exc: BaseException) -> bool:
        return "UniqueViolation" in type(exc).__name__


class NullLedger:
    """No history and no dedupe — for tests and one-off CLI runs."""

    async def enqueue(self, spec: IngestSpec) -> JobRecord | None:
        return JobRecord(
            id=uuid4().hex,
            source_id=spec.source_id,
            status=JobStatus.QUEUED,
            enqueued_at=_now(),
        )

    async def claim(self, job_id: str, worker: str) -> JobRecord | None:
        return JobRecord(
            id=job_id,
            source_id="",
            status=JobStatus.RUNNING,
            started_at=_now(),
            worker=worker,
        )

    async def heartbeat(self, job_id: str) -> None:
        return None

    async def finish(self, job_id: str, report: Any) -> None:
        return None

    async def fail(self, job_id: str, error: str, kind: str) -> None:
        return None

    async def cancel(self, job_id: str) -> None:
        return None

    async def cancelled(self, job_id: str, reason: str = "cancelled") -> None:
        return None

    async def get(self, job_id: str) -> JobRecord | None:
        return None

    async def active(self, source_id: str) -> JobRecord | None:
        return None

    async def list(
        self,
        *,
        source_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[JobRecord]:
        return []


__all__ = [
    "IngestSpec",
    "JobStatus",
    "JobLedger",
    "JobRecord",
    "NullLedger",
    "PostgresJobLedger",
    "SqliteJobLedger",
]
