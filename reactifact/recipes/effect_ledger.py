"""Business-key effect ledger helpers: immutable intent, separate attempts.

A refund (or any external side effect) needs an idempotency identity that
belongs to the business object, not to a question id or a policy version.
This recipe provides a small SQLite reference implementation plus the
PostgreSQL DDL shape:

- one immutable **intent** row per `(order_id, kind)` (written before the
  external call), keyed by the business order id; attempts live in a separate
  log and never define identity;
- lookups by `order_id` (not by key string) and a documented default key
  `f"{kind}:{order_id}"` (for refunds: `refund:{order_id}`);
- short lock acquisition before reading/settling rows, with a retryable
  `EffectLockTimeout`; the SQLite reference uses `BEGIN IMMEDIATE` and
  `busy_timeout`, while `POSTGRES_LEDGER_DDL` documents the advisory lock
  shape for a PostgreSQL adapter;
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
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
    status: Literal["pending", "succeeded", "failed"] = "pending"
    error: str = ""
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


POSTGRES_LEDGER_DDL = """\
-- Intent: immutable identity per business object; attempts are separate rows.
CREATE TABLE IF NOT EXISTS effect_intents (
    order_id        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    payload_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (order_id, kind)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_effect_intent_refund_order
    ON effect_intents (order_id) WHERE kind = 'refund';
CREATE TABLE IF NOT EXISTS effect_attempts (
    attempt_id      BIGSERIAL PRIMARY KEY,
    order_id        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    error           TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (order_id, kind) REFERENCES effect_intents (order_id, kind)
);
-- Before reading/writing a business key, lock it in a transaction:
--   SELECT pg_advisory_xact_lock(hashtext(kind || ':' || order_id));
-- Use lock_timeout (e.g. 3s) and retry on lock_not_available.
"""


def _json(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), sort_keys=True, ensure_ascii=False, default=str)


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
                    created_at      TEXT NOT NULL,
                    updated_at      TEXT NOT NULL,
                    FOREIGN KEY (order_id, kind)
                        REFERENCES effect_intents (order_id, kind)
                );
                """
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
        status: Literal["succeeded", "failed"],
        error: str = "",
        lock_timeout: float = 3.0,
    ) -> EffectAttempt:
        if status not in ("succeeded", "failed"):
            raise ValueError("finish_attempt status must be 'succeeded' or 'failed'")
        with self._lock:
            self._begin(lock_timeout)
            try:
                now = self._db_now()
                cursor = self._conn.execute(
                    "UPDATE effect_attempts SET status = ?, error = ?, updated_at = ? "
                    "WHERE attempt_id = ? AND status = 'pending'",
                    (status, error, now, attempt_id),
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
            digest_payload = {
                "cutoff": cutoff_raw,
                "db_now": db_now_raw,
                "selected": selected,
            }
            digest = hashlib.sha256(
                canonical_json(digest_payload).encode("utf-8")
            ).hexdigest()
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


__all__ = [
    "EffectAttempt",
    "EffectIntent",
    "EffectLedger",
    "EffectLockTimeout",
    "EffectOperationLocked",
    "IntentStatus",
    "POSTGRES_LEDGER_DDL",
    "PruneReport",
]
