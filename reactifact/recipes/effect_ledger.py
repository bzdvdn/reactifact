"""Business-key effect ledger helpers: immutable intent, separate attempts.

A refund (or any external side effect) needs an idempotency identity that
belongs to the business object, not to a question id or a policy version.
This recipe provides a SQLite reference implementation plus a shared
PostgreSQL DDL shape, a production psycopg adapter and an idempotent migration
helper:

- one immutable **intent** row per `(order_id, kind)` (written before the
  external call), keyed by the business order id; attempts live in a separate
  log and never define identity;
- lookups by `order_id` (not by key string) and a documented default key
  `f"{kind}:{order_id}"` (for refunds: `refund:{order_id}`);
- short lock acquisition before reading/settling rows, with a retryable
  `EffectLockTimeout`; the SQLite reference uses `BEGIN IMMEDIATE` and
  `busy_timeout`, while `PostgresEffectLedger` uses transaction-local
  `lock_timeout` plus `pg_advisory_xact_lock(hashtext('kind:order_id'))`;
- deterministic reconciliation of pending rows by business key;
- retention pruning that is separate from trace retention, uses the database's
  current time, refuses open/pending rows and caller-protected keys, caps each
  run, and returns a dry-run digest of the would-delete set.

The helper never pretends to erase an external side effect: compensation is a
new explicitly recorded state, not a rollback.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .._pg_schema import (
    DEFAULT_PG_SCHEMA,
    prepare_pg_schema,
    qualify_pg_sql,
    validate_pg_schema,
)
from ..hashing import canonical_json

LedgerStatus = Literal["pending", "succeeded", "failed", "compensated"]


class EffectLockTimeout(RuntimeError):
    """Raised when the ledger lock is held longer than the caller's timeout."""


class EffectOperationLocked(RuntimeError):
    """Raised when an intent is already settled and cannot be re-reserved."""


class IntentStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    COMPENSATED = "compensated"


class EffectIntent(BaseModel):
    """Immutable business intent; `status` is the only mutable field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    order_id: str
    kind: str = "refund"
    idempotency_key: str = ""
    status: IntentStatus = IntentStatus.PENDING
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @field_validator("order_id", "kind")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("order_id and kind must be non-empty")
        return value.strip()


class EffectAttempt(BaseModel):
    """One external-call attempt, always owned by an intent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: int
    order_id: str
    kind: str = "refund"
    idempotency_key: str = ""
    status: Literal["pending", "succeeded", "failed", "unknown"] = "pending"
    error: str = ""
    receipt: dict[str, Any] | None = None
    created_at: str = ""
    updated_at: str = ""


class PruneReport(BaseModel):
    """Dry-run/actual retention report for the effect ledger."""

    dry_run: bool = True
    cutoff: str = ""
    db_now: str = ""
    total_rows: int = 0
    candidate_count: int = 0
    selected_count: int = 0
    deleted_count: int = 0
    deletion_cap: int = 0
    digest: str = ""
    refused: list[dict[str, str]] = Field(default_factory=list)
    selected: list[dict[str, str]] = Field(default_factory=list)


_INTENT_TABLE_DDL = """\
CREATE TABLE IF NOT EXISTS effect_intents (
    order_id        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    payload_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (order_id, kind)
)"""

_REFUND_INDEX_DDL = """\
CREATE UNIQUE INDEX IF NOT EXISTS uq_effect_intent_refund_order
    ON effect_intents (order_id) WHERE kind = 'refund'"""

_ATTEMPT_TABLE_DDL = """\
CREATE TABLE IF NOT EXISTS effect_attempts (
    attempt_id      BIGSERIAL PRIMARY KEY,
    order_id        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    error           TEXT NOT NULL DEFAULT '',
    receipt_json    JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (order_id, kind) REFERENCES effect_intents (order_id, kind)
)"""

_POSTGRES_LOCK_COMMENT = """\
-- Before reading/writing a business key, lock it in a transaction:
--   SELECT pg_advisory_xact_lock(hashtext(kind || ':' || order_id));
-- Use lock_timeout (e.g. 3s) and retry on lock_not_available.
"""


@dataclass(frozen=True)
class LedgerMigration:
    """One ordered, idempotent PostgreSQL ledger schema migration."""

    version: str
    statements: tuple[str, ...]


#: Ordered migrations for the PostgreSQL ledger shape. `apply_postgres_ledger_migrations`
#: records applied versions in `effect_ledger_migrations`; already-created
#: pre-release tables are adopted idempotently because statements use IF NOT EXISTS.
POSTGRES_LEDGER_MIGRATIONS: tuple[LedgerMigration, ...] = (
    LedgerMigration(
        "0001_initial",
        (_INTENT_TABLE_DDL, _REFUND_INDEX_DDL, _ATTEMPT_TABLE_DDL),
    ),
    LedgerMigration(
        "0002_attempt_outcomes",
        ("ALTER TABLE effect_attempts ADD COLUMN IF NOT EXISTS receipt_json JSONB",),
    ),
)

POSTGRES_LEDGER_DDL = (
    "-- Intent: immutable identity per business object; attempts are separate rows.\n"
    f"{_INTENT_TABLE_DDL};\n"
    f"{_REFUND_INDEX_DDL};\n"
    f"{_ATTEMPT_TABLE_DDL};\n"
    f"{_POSTGRES_LOCK_COMMENT}"
)

_POSTGRES_LEDGER_TABLES = (
    "effect_intents",
    "effect_attempts",
    "effect_ledger_migrations",
)
_INTENT_COLUMNS = (
    "order_id, kind, idempotency_key, status, payload_json, created_at, updated_at"
)
_ATTEMPT_COLUMNS = (
    "attempt_id, order_id, kind, idempotency_key, status, error, receipt_json, "
    "created_at, updated_at"
)
_POSTGRES_MIGRATIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS effect_ledger_migrations ("
    "version TEXT PRIMARY KEY, "
    "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


def postgres_ledger_ddl(schema: str | None = DEFAULT_PG_SCHEMA) -> str:
    """Return `POSTGRES_LEDGER_DDL` qualified for `schema` (default `reactifact`)."""
    validated = validate_pg_schema(schema)
    return qualify_pg_sql(
        POSTGRES_LEDGER_DDL,
        validated,
        ("effect_intents", "effect_attempts"),
    )


def apply_postgres_ledger_migrations(
    cursor: Any,
    *,
    schema: str | None = DEFAULT_PG_SCHEMA,
) -> list[str]:
    """Apply pending PostgreSQL ledger migrations on a DB-API cursor.

    Calls `prepare_pg_schema` (creates the schema and guards legacy tables in
    the old search_path schema), creates `effect_ledger_migrations`, then runs
    each unapplied `POSTGRES_LEDGER_MIGRATIONS` entry and records its version.
    The caller owns the transaction/commit. Returns versions applied now.
    """
    schema = validate_pg_schema(schema)

    def q(sql: str) -> str:
        return qualify_pg_sql(sql, schema, _POSTGRES_LEDGER_TABLES)

    prepare_pg_schema(
        cursor,
        schema=schema,
        tables=("effect_intents", "effect_attempts", "effect_ledger_migrations"),
        legacy_tables=("effect_intents", "effect_attempts"),
    )
    cursor.execute(q(_POSTGRES_MIGRATIONS_DDL))
    cursor.execute(q("SELECT version FROM effect_ledger_migrations ORDER BY version"))
    applied = {str(row[0]) for row in cursor.fetchall()}
    newly_applied: list[str] = []
    for migration in POSTGRES_LEDGER_MIGRATIONS:
        if migration.version in applied:
            continue
        for statement in migration.statements:
            cursor.execute(q(statement))
        cursor.execute(
            q("INSERT INTO effect_ledger_migrations (version) VALUES (%s)"),
            (migration.version,),
        )
        newly_applied.append(migration.version)
    return newly_applied


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), sort_keys=True, ensure_ascii=False, default=str)


def _json_optional(value: Mapping[str, Any] | None) -> str | None:
    return None if value is None else _json(value)


def _parse_receipt(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    return None


def _prune_digest(
    cutoff_raw: str,
    db_now_raw: str,
    selected: list[dict[str, str]],
) -> str:
    digest_payload = {
        "cutoff": cutoff_raw,
        "db_now": db_now_raw,
        "selected": selected,
    }
    return hashlib.sha256(canonical_json(digest_payload).encode("utf-8")).hexdigest()


def _pg_timestamp(value: Any) -> str:
    """Normalize a DB timestamp/datetime to the ledger's UTC second format."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if parsed.tzinfo is None:
        return parsed.strftime("%Y-%m-%d %H:%M:%S")
    return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _pg_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    return {}


class EffectLedger:
    """SQLite reference ledger for business-keyed external effects."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, timeout=3.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> EffectLedger:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS effect_intents (
                    order_id        TEXT NOT NULL,
                    kind            TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'pending',
                    payload_json    TEXT NOT NULL DEFAULT '{}',
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    PRIMARY KEY (order_id, kind)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_effect_intent_refund_order
                    ON effect_intents (order_id) WHERE kind = 'refund';
                CREATE TABLE IF NOT EXISTS effect_attempts (
                    attempt_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id        TEXT NOT NULL,
                    kind            TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'pending',
                    error           TEXT NOT NULL DEFAULT '',
                    receipt_json    TEXT,
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    FOREIGN KEY (order_id, kind)
                        REFERENCES effect_intents (order_id, kind)
                );
                """
            )
            columns = {
                str(row["name"])
                for row in self._conn.execute("PRAGMA table_info(effect_attempts)")
            }
            if "receipt_json" not in columns:
                # Adopt ledgers created before attempt receipts were added.
                self._conn.execute(
                    "ALTER TABLE effect_attempts ADD COLUMN receipt_json TEXT"
                )

    def _begin(self, lock_timeout: float) -> None:
        # SQLite's busy timeout is a retry budget; BEGIN IMMEDIATE acquires the
        # write lock before reading so two workers cannot race an intent row.
        self._conn.execute(f"PRAGMA busy_timeout = {int(lock_timeout * 1000)}")
        try:
            self._conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise EffectLockTimeout(
                    f"effect ledger lock timed out after {lock_timeout:g}s"
                ) from exc
            raise

    @staticmethod
    def _now(db_now: str) -> str:
        return db_now

    def _db_now(self) -> str:
        row = self._conn.execute("SELECT CURRENT_TIMESTAMP AS now").fetchone()
        return str(row["now"])

    @staticmethod
    def _intent(row: sqlite3.Row) -> EffectIntent:
        return EffectIntent(
            order_id=row["order_id"],
            kind=row["kind"],
            idempotency_key=row["idempotency_key"],
            status=IntentStatus(row["status"]),
            payload=json.loads(row["payload_json"] or "{}"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _attempt(row: sqlite3.Row) -> EffectAttempt:
        return EffectAttempt(
            attempt_id=int(row["attempt_id"]),
            order_id=row["order_id"],
            kind=row["kind"],
            idempotency_key=row["idempotency_key"],
            status=row["status"],
            error=row["error"],
            receipt=_parse_receipt(row["receipt_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def reserve_intent(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        payload: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        lock_timeout: float = 3.0,
    ) -> tuple[EffectIntent, bool]:
        """Return `(intent, created)`; never rewrites an existing identity.

        The default key is `f"{kind}:{order_id}"` (for refunds:
        `refund:{order_id}`). Duplicate reservations return the existing row,
        so two sessions/workers settle on the same external identity.
        """
        key = idempotency_key or f"{kind}:{order_id}"
        with self._lock:
            self._begin(lock_timeout)
            try:
                row = self._conn.execute(
                    "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                    (order_id, kind),
                ).fetchone()
                if row is not None:
                    self._conn.commit()
                    return self._intent(row), False
                now = self._db_now()
                self._conn.execute(
                    "INSERT INTO effect_intents "
                    "(order_id, kind, idempotency_key, status, payload_json, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        order_id,
                        kind,
                        key,
                        IntentStatus.PENDING.value,
                        _json(payload or {}),
                        now,
                        now,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            created = self._conn.execute(
                "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                (order_id, kind),
            ).fetchone()
            return self._intent(created), True

    def get_intent(self, order_id: str, *, kind: str = "refund") -> EffectIntent | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                (order_id, kind),
            ).fetchone()
            return self._intent(row) if row is not None else None

    def start_attempt(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        idempotency_key: str | None = None,
        lock_timeout: float = 3.0,
    ) -> EffectAttempt:
        """Append a pending attempt to an existing intent (intent first)."""
        with self._lock:
            self._begin(lock_timeout)
            try:
                row = self._conn.execute(
                    "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                    (order_id, kind),
                ).fetchone()
                if row is None:
                    raise ValueError(
                        f"no effect intent for order_id={order_id!r}, kind={kind!r}; "
                        "call reserve_intent() before the external call"
                    )
                if row["status"] != IntentStatus.PENDING.value:
                    raise EffectOperationLocked(
                        f"intent {order_id!r} ({kind}) is {row['status']}; "
                        "only pending intents can start a new attempt"
                    )
                now = self._db_now()
                key = idempotency_key or str(row["idempotency_key"])
                cursor = self._conn.execute(
                    "INSERT INTO effect_attempts "
                    "(order_id, kind, idempotency_key, status, error, created_at, "
                    "updated_at) VALUES (?, ?, ?, 'pending', '', ?, ?)",
                    (order_id, kind, key, now, now),
                )
                attempt_id = cursor.lastrowid
                if attempt_id is None:
                    raise RuntimeError("effect attempt insert returned no row id")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            attempt_row = self._conn.execute(
                "SELECT * FROM effect_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
            return self._attempt(attempt_row)

    def finish_attempt(
        self,
        attempt_id: int,
        *,
        status: Literal["succeeded", "failed", "unknown"],
        error: str = "",
        receipt: Mapping[str, Any] | None = None,
        lock_timeout: float = 3.0,
    ) -> EffectAttempt:
        if status not in ("succeeded", "failed", "unknown"):
            raise ValueError(
                "finish_attempt status must be 'succeeded', 'failed' or 'unknown'"
            )
        with self._lock:
            self._begin(lock_timeout)
            try:
                now = self._db_now()
                cursor = self._conn.execute(
                    "UPDATE effect_attempts SET status = ?, error = ?, "
                    "receipt_json = ?, updated_at = ? "
                    "WHERE attempt_id = ? AND status = 'pending'",
                    (status, error, _json_optional(receipt), now, attempt_id),
                )
                if cursor.rowcount == 0:
                    raise ValueError(
                        f"unknown or already finished attempt {attempt_id}"
                    )
                row = self._conn.execute(
                    "SELECT * FROM effect_attempts WHERE attempt_id = ?",
                    (attempt_id,),
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return self._attempt(row)

    def settle_intent(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        status: Literal["succeeded", "failed", "compensated"],
        lock_timeout: float = 3.0,
    ) -> EffectIntent:
        """Transition a pending intent to a terminal state (or compensate)."""
        if status not in ("succeeded", "failed", "compensated"):
            raise ValueError(
                "settle_intent status must be succeeded, failed or compensated"
            )
        with self._lock:
            self._begin(lock_timeout)
            try:
                row = self._conn.execute(
                    "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                    (order_id, kind),
                ).fetchone()
                if row is None:
                    raise ValueError(
                        f"no effect intent for order_id={order_id!r}, kind={kind!r}"
                    )
                current = row["status"]
                if current == status:
                    self._conn.commit()
                    return self._intent(row)
                allowed = {
                    "pending": {"succeeded", "failed", "compensated"},
                    "succeeded": {"compensated"},
                    "failed": set(),
                    "compensated": set(),
                }
                if status not in allowed.get(current, set()):
                    raise ValueError(
                        f"cannot transition effect intent {order_id!r} from "
                        f"{current!r} to {status!r}"
                    )
                now = self._db_now()
                self._conn.execute(
                    "UPDATE effect_intents SET status = ?, updated_at = ? "
                    "WHERE order_id = ? AND kind = ?",
                    (status, now, order_id, kind),
                )
                updated = self._conn.execute(
                    "SELECT * FROM effect_intents WHERE order_id = ? AND kind = ?",
                    (order_id, kind),
                ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return self._intent(updated)

    def attempts(self, order_id: str, *, kind: str = "refund") -> list[EffectAttempt]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM effect_attempts WHERE order_id = ? AND kind = ? "
                "ORDER BY attempt_id",
                (order_id, kind),
            ).fetchall()
            return [self._attempt(row) for row in rows]

    def pending_intents(self, *, kind: str | None = None) -> list[EffectIntent]:
        query = "SELECT * FROM effect_intents WHERE status = 'pending'"
        args: tuple[Any, ...] = ()
        if kind is not None:
            query += " AND kind = ?"
            args = (kind,)
        query += " ORDER BY created_at, order_id, kind"
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
            return [self._intent(row) for row in rows]

    def reconcile_pending(
        self,
        resolver: Callable[[EffectIntent], Literal["succeeded", "failed", "keep"]],
        *,
        kind: str | None = None,
        lock_timeout: float = 3.0,
    ) -> list[EffectIntent]:
        """Settle pending intents deterministically by business order id.

        `resolver` reads the external system for one intent and returns
        `succeeded`, `failed` or `keep` (unknown; retry later). A resolver error
        leaves the intent pending for the next reconciliation pass.
        """
        settled: list[EffectIntent] = []
        for intent in self.pending_intents(kind=kind):
            try:
                outcome = resolver(intent)
            except Exception:  # noqa: BLE001 — unresolved stays pending
                continue
            if outcome == "keep":
                continue
            settled.append(
                self.settle_intent(
                    intent.order_id,
                    kind=intent.kind,
                    status=outcome,
                    lock_timeout=lock_timeout,
                )
            )
        return settled

    def prune(
        self,
        *,
        max_age_days: int,
        dry_run: bool = True,
        protected_keys: Iterable[str] = (),
        absolute_limit: int = 1000,
        max_fraction: float = 0.25,
        now: datetime | None = None,
    ) -> PruneReport:
        """Prune old ledger rows using DB time, caps and protected keys.

        Retention here is independent from trace retention: callers choose a
        window covering `max(longest retry window, longest approval window) +
        margin`. Pending intents and any intent with a pending attempt are
        refused, as are `protected_keys` (for example keys referenced by a
        pending approval decision). The digest binds the would-delete set to
        the cutoff and database `now()`.
        """
        if max_age_days < 0:
            raise ValueError("max_age_days must be >= 0")
        if not 0 < max_fraction <= 1:
            raise ValueError("max_fraction must be in (0, 1]")
        protected = {str(key) for key in protected_keys}
        with self._lock:
            db_now_raw = (
                now.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
                if now is not None
                else self._db_now()
            )
            db_now = datetime.strptime(db_now_raw, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=UTC
            )
            cutoff = db_now - timedelta(days=max_age_days)
            cutoff_raw = cutoff.strftime("%Y-%m-%d %H:%M:%S")
            rows = self._conn.execute(
                "SELECT * FROM effect_intents ORDER BY order_id, kind"
            ).fetchall()
            total = len(rows)
            candidates: list[dict[str, str]] = []
            refused: list[dict[str, str]] = []
            for row in rows:
                identifier = f"{row['kind']}:{row['order_id']}"
                created = str(row["created_at"])
                if created >= cutoff_raw:
                    continue
                reason = ""
                if row["status"] == IntentStatus.PENDING.value:
                    reason = "open_reconciler"
                elif (
                    identifier in protected
                    or row["idempotency_key"] in protected
                    or row["order_id"] in protected
                ):
                    reason = "protected_key"
                else:
                    pending_attempt = self._conn.execute(
                        "SELECT 1 FROM effect_attempts WHERE order_id = ? AND kind = ? "
                        "AND status = 'pending' LIMIT 1",
                        (row["order_id"], row["kind"]),
                    ).fetchone()
                    if pending_attempt is not None:
                        reason = "open_attempt"
                if reason:
                    refused.append({"key": identifier, "reason": reason})
                else:
                    candidates.append(
                        {
                            "key": identifier,
                            "order_id": row["order_id"],
                            "kind": row["kind"],
                        }
                    )
            cap = min(
                max(0, absolute_limit),
                max(0, int(total * max_fraction)),
            )
            selected = candidates[:cap] if cap else []
            digest = _prune_digest(cutoff_raw, db_now_raw, selected)
            report = PruneReport(
                dry_run=dry_run,
                cutoff=cutoff_raw,
                db_now=db_now_raw,
                total_rows=total,
                candidate_count=len(candidates),
                selected_count=len(selected),
                deletion_cap=cap,
                digest=digest,
                refused=refused,
                selected=selected,
            )
            if dry_run or not selected:
                return report
            self._begin(3.0)
            try:
                for item in selected:
                    self._conn.execute(
                        "DELETE FROM effect_attempts WHERE order_id = ? AND kind = ?",
                        (item["order_id"], item["kind"]),
                    )
                    self._conn.execute(
                        "DELETE FROM effect_intents WHERE order_id = ? AND kind = ?",
                        (item["order_id"], item["kind"]),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return report.model_copy(update={"deleted_count": len(selected)})


class PostgresEffectLedger:
    """PostgreSQL ledger for business-keyed external effects (`pg` extra).

    Same synchronous API as `EffectLedger`, backed by psycopg3 and safe for a
    worker fleet: schema defaults to `reactifact` (`schema=None` uses the
    legacy search_path), writes take a transaction-local `lock_timeout` and an
    advisory lock on `hashtext('kind:order_id')` (the business key), and
    `apply_migrations()` runs the idempotent `POSTGRES_LEDGER_MIGRATIONS`
    (adopting pre-release tables created from `POSTGRES_LEDGER_DDL`). Requires
    `pip install "reactifact[pg]"`.
    """

    def __init__(
        self,
        dsn: str,
        *,
        schema: str | None = DEFAULT_PG_SCHEMA,
    ) -> None:
        from .._extras import require_extra

        self._psycopg = require_extra("PostgresEffectLedger", "psycopg", "pg")
        self.dsn = dsn
        self.schema = validate_pg_schema(schema)
        self._lock = threading.RLock()
        self._conn = self._psycopg.connect(self.dsn)
        try:
            self.apply_migrations()
        except Exception:
            self._conn.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> PostgresEffectLedger:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _q(self, sql: str) -> str:
        return qualify_pg_sql(sql, self.schema, _POSTGRES_LEDGER_TABLES)

    def apply_migrations(self) -> list[str]:
        """Apply pending schema migrations on this ledger's connection."""
        with self._lock:
            cur = self._conn.cursor()
            try:
                applied = apply_postgres_ledger_migrations(cur, schema=self.schema)
                self._conn.commit()
            except Exception:
                self._rollback()
                raise
            finally:
                cur.close()
        return applied

    def _rollback(self) -> None:
        with suppress(Exception):
            self._conn.rollback()

    @staticmethod
    def _is_lock_timeout(exc: BaseException) -> bool:
        if getattr(exc, "sqlstate", None) == "55P03":
            return True
        name = type(exc).__name__
        if "LockNotAvailable" in name or "LockTimeout" in name:
            return True
        return "lock timeout" in str(exc).lower()

    @contextmanager
    def _read(self) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._rollback()
                raise
            finally:
                cur.close()

    @contextmanager
    def _transaction(
        self,
        lock_timeout: float,
        *,
        order_id: str | None = None,
        kind: str | None = None,
    ) -> Iterator[Any]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                timeout_ms = max(1, int(lock_timeout * 1000))
                cur.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{timeout_ms}ms",),
                )
                if order_id is not None and kind is not None:
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(%s))",
                        (f"{kind}:{order_id}",),
                    )
                yield cur
                self._conn.commit()
            except Exception as exc:
                self._rollback()
                if self._is_lock_timeout(exc):
                    raise EffectLockTimeout(
                        f"effect ledger lock timed out after {lock_timeout:g}s"
                    ) from exc
                raise
            finally:
                cur.close()

    @staticmethod
    def _now(cur: Any) -> str:
        cur.execute("SELECT CURRENT_TIMESTAMP")
        row = cur.fetchone()
        return _pg_timestamp(row[0] if row else None)

    @staticmethod
    def _intent(row: tuple[Any, ...]) -> EffectIntent:
        return EffectIntent(
            order_id=str(row[0]),
            kind=str(row[1]),
            idempotency_key=str(row[2]),
            status=IntentStatus(str(row[3])),
            payload=_pg_payload(row[4]),
            created_at=_pg_timestamp(row[5]),
            updated_at=_pg_timestamp(row[6]),
        )

    @staticmethod
    def _attempt(row: tuple[Any, ...]) -> EffectAttempt:
        return EffectAttempt(
            attempt_id=int(row[0]),
            order_id=str(row[1]),
            kind=str(row[2]),
            idempotency_key=str(row[3]),
            status=row[4],
            error=str(row[5] or ""),
            receipt=_parse_receipt(row[6]),
            created_at=_pg_timestamp(row[7]),
            updated_at=_pg_timestamp(row[8]),
        )

    def reserve_intent(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        payload: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        lock_timeout: float = 3.0,
    ) -> tuple[EffectIntent, bool]:
        """Return `(intent, created)`; never rewrites an existing identity."""
        key = idempotency_key or f"{kind}:{order_id}"
        with self._transaction(lock_timeout, order_id=order_id, kind=kind) as cur:
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            row = cur.fetchone()
            if row is not None:
                return self._intent(row), False
            now = self._now(cur)
            cur.execute(
                self._q(
                    "INSERT INTO effect_intents (order_id, kind, idempotency_key, "
                    "status, payload_json, created_at, updated_at) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)"
                ),
                (
                    order_id,
                    kind,
                    key,
                    IntentStatus.PENDING.value,
                    _json(payload or {}),
                    now,
                    now,
                ),
            )
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            created = cur.fetchone()
            return self._intent(created), True

    def get_intent(self, order_id: str, *, kind: str = "refund") -> EffectIntent | None:
        with self._read() as cur:
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            row = cur.fetchone()
            return self._intent(row) if row is not None else None

    def start_attempt(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        idempotency_key: str | None = None,
        lock_timeout: float = 3.0,
    ) -> EffectAttempt:
        """Append a pending attempt to an existing intent (intent first)."""
        with self._transaction(lock_timeout, order_id=order_id, kind=kind) as cur:
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(
                    f"no effect intent for order_id={order_id!r}, kind={kind!r}; "
                    "call reserve_intent() before the external call"
                )
            if row[3] != IntentStatus.PENDING.value:
                raise EffectOperationLocked(
                    f"intent {order_id!r} ({kind}) is {row[3]}; "
                    "only pending intents can start a new attempt"
                )
            now = self._now(cur)
            key = idempotency_key or str(row[2])
            cur.execute(
                self._q(
                    "INSERT INTO effect_attempts (order_id, kind, idempotency_key, "
                    "status, error, created_at, updated_at) "
                    "VALUES (%s, %s, %s, 'pending', '', %s, %s) "
                    f"RETURNING {_ATTEMPT_COLUMNS}"
                ),
                (order_id, kind, key, now, now),
            )
            inserted = cur.fetchone()
            return self._attempt(inserted)

    def finish_attempt(
        self,
        attempt_id: int,
        *,
        status: Literal["succeeded", "failed", "unknown"],
        error: str = "",
        receipt: Mapping[str, Any] | None = None,
        lock_timeout: float = 3.0,
    ) -> EffectAttempt:
        if status not in ("succeeded", "failed", "unknown"):
            raise ValueError(
                "finish_attempt status must be 'succeeded', 'failed' or 'unknown'"
            )
        with self._transaction(lock_timeout) as cur:
            now = self._now(cur)
            cur.execute(
                self._q(
                    "UPDATE effect_attempts SET status = %s, error = %s, "
                    "receipt_json = %s::jsonb, updated_at = %s "
                    "WHERE attempt_id = %s AND status = 'pending' "
                    f"RETURNING {_ATTEMPT_COLUMNS}"
                ),
                (
                    status,
                    error,
                    _json_optional(receipt),
                    now,
                    attempt_id,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(f"unknown or already finished attempt {attempt_id}")
            return self._attempt(row)

    def settle_intent(
        self,
        order_id: str,
        *,
        kind: str = "refund",
        status: Literal["succeeded", "failed", "compensated"],
        lock_timeout: float = 3.0,
    ) -> EffectIntent:
        """Transition a pending intent to a terminal state (or compensate)."""
        if status not in ("succeeded", "failed", "compensated"):
            raise ValueError(
                "settle_intent status must be succeeded, failed or compensated"
            )
        with self._transaction(lock_timeout, order_id=order_id, kind=kind) as cur:
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(
                    f"no effect intent for order_id={order_id!r}, kind={kind!r}"
                )
            current = str(row[3])
            if current == status:
                return self._intent(row)
            allowed = {
                "pending": {"succeeded", "failed", "compensated"},
                "succeeded": {"compensated"},
                "failed": set(),
                "compensated": set(),
            }
            if status not in allowed.get(current, set()):
                raise ValueError(
                    f"cannot transition effect intent {order_id!r} from "
                    f"{current!r} to {status!r}"
                )
            now = self._now(cur)
            cur.execute(
                self._q(
                    "UPDATE effect_intents SET status = %s, updated_at = %s "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (status, now, order_id, kind),
            )
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "WHERE order_id = %s AND kind = %s"
                ),
                (order_id, kind),
            )
            updated = cur.fetchone()
            return self._intent(updated)

    def attempts(self, order_id: str, *, kind: str = "refund") -> list[EffectAttempt]:
        with self._read() as cur:
            cur.execute(
                self._q(
                    f"SELECT {_ATTEMPT_COLUMNS} FROM effect_attempts "
                    "WHERE order_id = %s AND kind = %s ORDER BY attempt_id"
                ),
                (order_id, kind),
            )
            return [self._attempt(row) for row in cur.fetchall()]

    def pending_intents(self, *, kind: str | None = None) -> list[EffectIntent]:
        query = f"SELECT {_INTENT_COLUMNS} FROM effect_intents WHERE status = 'pending'"
        args: tuple[Any, ...] = ()
        if kind is not None:
            query += " AND kind = %s"
            args = (kind,)
        query += " ORDER BY created_at, order_id, kind"
        with self._read() as cur:
            cur.execute(self._q(query), args)
            return [self._intent(row) for row in cur.fetchall()]

    def reconcile_pending(
        self,
        resolver: Callable[[EffectIntent], Literal["succeeded", "failed", "keep"]],
        *,
        kind: str | None = None,
        lock_timeout: float = 3.0,
    ) -> list[EffectIntent]:
        """Settle pending intents deterministically by business order id."""
        settled: list[EffectIntent] = []
        for intent in self.pending_intents(kind=kind):
            try:
                outcome = resolver(intent)
            except Exception:  # noqa: BLE001 — unresolved stays pending
                continue
            if outcome == "keep":
                continue
            settled.append(
                self.settle_intent(
                    intent.order_id,
                    kind=intent.kind,
                    status=outcome,
                    lock_timeout=lock_timeout,
                )
            )
        return settled

    def prune(
        self,
        *,
        max_age_days: int,
        dry_run: bool = True,
        protected_keys: Iterable[str] = (),
        absolute_limit: int = 1000,
        max_fraction: float = 0.25,
        now: datetime | None = None,
    ) -> PruneReport:
        """Prune old ledger rows using DB time, caps and protected keys."""
        if max_age_days < 0:
            raise ValueError("max_age_days must be >= 0")
        if not 0 < max_fraction <= 1:
            raise ValueError("max_fraction must be in (0, 1]")
        protected = {str(key) for key in protected_keys}
        with self._read() as cur:
            if now is not None:
                db_now_raw = now.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
            else:
                db_now_raw = self._now(cur)
            db_now = datetime.strptime(db_now_raw, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=UTC
            )
            cutoff = db_now - timedelta(days=max_age_days)
            cutoff_raw = cutoff.strftime("%Y-%m-%d %H:%M:%S")
            cur.execute(
                self._q(
                    f"SELECT {_INTENT_COLUMNS} FROM effect_intents "
                    "ORDER BY order_id, kind"
                )
            )
            rows = cur.fetchall()
            total = len(rows)
            candidates: list[dict[str, str]] = []
            refused: list[dict[str, str]] = []
            for row in rows:
                order_id = str(row[0])
                kind = str(row[1])
                idempotency_key = str(row[2])
                intent_status = str(row[3])
                created = _pg_timestamp(row[5])
                identifier = f"{kind}:{order_id}"
                if created >= cutoff_raw:
                    continue
                reason = ""
                if intent_status == IntentStatus.PENDING.value:
                    reason = "open_reconciler"
                elif (
                    identifier in protected
                    or idempotency_key in protected
                    or order_id in protected
                ):
                    reason = "protected_key"
                else:
                    cur.execute(
                        self._q(
                            "SELECT 1 FROM effect_attempts WHERE order_id = %s "
                            "AND kind = %s AND status = 'pending' LIMIT 1"
                        ),
                        (order_id, kind),
                    )
                    if cur.fetchone() is not None:
                        reason = "open_attempt"
                if reason:
                    refused.append({"key": identifier, "reason": reason})
                else:
                    candidates.append(
                        {
                            "key": identifier,
                            "order_id": order_id,
                            "kind": kind,
                        }
                    )
            cap = min(
                max(0, absolute_limit),
                max(0, int(total * max_fraction)),
            )
            selected = candidates[:cap] if cap else []
            digest = _prune_digest(cutoff_raw, db_now_raw, selected)
            report = PruneReport(
                dry_run=dry_run,
                cutoff=cutoff_raw,
                db_now=db_now_raw,
                total_rows=total,
                candidate_count=len(candidates),
                selected_count=len(selected),
                deletion_cap=cap,
                digest=digest,
                refused=refused,
                selected=selected,
            )
        if dry_run or not selected:
            return report
        with self._transaction(3.0) as cur:
            for item in selected:
                cur.execute(
                    self._q(
                        "DELETE FROM effect_attempts WHERE order_id = %s AND kind = %s"
                    ),
                    (item["order_id"], item["kind"]),
                )
                cur.execute(
                    self._q(
                        "DELETE FROM effect_intents WHERE order_id = %s AND kind = %s"
                    ),
                    (item["order_id"], item["kind"]),
                )
        return report.model_copy(update={"deleted_count": len(selected)})


__all__ = [
    "EffectAttempt",
    "EffectIntent",
    "EffectLedger",
    "EffectLockTimeout",
    "EffectOperationLocked",
    "IntentStatus",
    "LedgerMigration",
    "POSTGRES_LEDGER_DDL",
    "POSTGRES_LEDGER_MIGRATIONS",
    "PostgresEffectLedger",
    "PruneReport",
    "apply_postgres_ledger_migrations",
    "postgres_ledger_ddl",
]
