"""PostgreSQL effect ledger adapter and migration helpers via a fake driver."""

from __future__ import annotations

import json
import os
import re
import sys
import types
from datetime import UTC, datetime
from typing import Any

import pytest
from reactifact.recipes import (
    POSTGRES_LEDGER_DDL,
    POSTGRES_LEDGER_MIGRATIONS,
    EffectLockTimeout,
    EffectOperationLocked,
    IntentStatus,
    PostgresEffectLedger,
    apply_postgres_ledger_migrations,
    postgres_ledger_ddl,
)

_TABLE_RE = re.compile(
    r'"[A-Za-z_][A-Za-z0-9_]*"\.'
    r'"(effect_intents|effect_attempts|effect_ledger_migrations)"'
)


def _legacy_sql(sql: str) -> str:
    return _TABLE_RE.sub(r"\1", sql)


def _as_dt(value: Any) -> Any:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    return value


class LockNotAvailable(RuntimeError):
    sqlstate = "55P03"


class _PgState:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        self.intents: dict[tuple[str, str], dict[str, Any]] = {}
        self.attempts: dict[int, dict[str, Any]] = {}
        self.migrations: set[str] = set()
        self.next_attempt_id = 1
        self.raw_executed: list[tuple[str, tuple[Any, ...]]] = []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.rollbacks = 0
        self.connects = 0
        self.closes = 0
        self.lock_timeout_error: BaseException | None = None

    def intent_row(self, intent: dict[str, Any]) -> tuple[Any, ...]:
        return (
            intent["order_id"],
            intent["kind"],
            intent["idempotency_key"],
            intent["status"],
            intent["payload"],
            intent["created_at"],
            intent["updated_at"],
        )

    def attempt_row(self, attempt: dict[str, Any]) -> tuple[Any, ...]:
        return (
            attempt["attempt_id"],
            attempt["order_id"],
            attempt["kind"],
            attempt["idempotency_key"],
            attempt["status"],
            attempt["error"],
            attempt["receipt_json"],
            attempt["created_at"],
            attempt["updated_at"],
        )

    def handle(self, sql: str, args: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        if sql.startswith("SELECT c.relname"):
            return [("effect_intents",), ("effect_attempts",)]
        if sql.startswith("SELECT 1 FROM pg_namespace"):
            return [("1",)]
        if sql.startswith("CREATE TABLE IF NOT EXISTS effect_ledger_migrations"):
            return []
        if sql.startswith("SELECT version FROM effect_ledger_migrations"):
            return [(version,) for version in sorted(self.migrations)]
        if sql.startswith("INSERT INTO effect_ledger_migrations"):
            self.migrations.add(str(args[0]))
            return []
        if (
            sql.startswith("CREATE TABLE")
            or sql.startswith("CREATE UNIQUE INDEX")
            or sql.startswith("ALTER TABLE")
        ):
            return []
        if sql.startswith("SELECT set_config('lock_timeout'"):
            return []
        if sql.startswith("SELECT pg_advisory_xact_lock"):
            if self.lock_timeout_error is not None:
                raise self.lock_timeout_error
            return []
        if sql == "SELECT CURRENT_TIMESTAMP":
            return [(self.now,)]
        if sql.startswith(
            "SELECT order_id, kind, idempotency_key, status, payload_json, "
            "created_at, updated_at FROM effect_intents WHERE order_id = %s"
        ):
            intent = self.intents.get((str(args[0]), str(args[1])))
            return [self.intent_row(intent)] if intent is not None else []
        if sql.startswith("INSERT INTO effect_intents"):
            order_id, kind, key, status, payload, created, updated = args
            self.intents[(str(order_id), str(kind))] = {
                "order_id": str(order_id),
                "kind": str(kind),
                "idempotency_key": str(key),
                "status": str(status),
                "payload": json.loads(str(payload)),
                "created_at": _as_dt(created),
                "updated_at": _as_dt(updated),
            }
            return []
        if sql.startswith("UPDATE effect_intents SET status"):
            status, updated, order_id, kind = args
            intent = self.intents.get((str(order_id), str(kind)))
            if intent is not None:
                intent["status"] = str(status)
                intent["updated_at"] = _as_dt(updated)
            return []
        if sql.startswith(
            "SELECT order_id, kind, idempotency_key, status, payload_json, "
            "created_at, updated_at FROM effect_intents WHERE status = 'pending'"
        ):
            rows = [
                self.intent_row(intent)
                for intent in self.intents.values()
                if intent["status"] == "pending"
                and ("AND kind = %s" not in sql or intent["kind"] == str(args[0]))
            ]
            rows.sort(key=lambda row: (row[5], row[0], row[1]))
            return rows
        if sql.startswith(
            "SELECT order_id, kind, idempotency_key, status, payload_json, "
            "created_at, updated_at FROM effect_intents ORDER BY order_id, kind"
        ):
            rows = [self.intent_row(intent) for intent in self.intents.values()]
            rows.sort(key=lambda row: (row[0], row[1]))
            return rows
        if sql.startswith("INSERT INTO effect_attempts"):
            order_id, kind, key, created, updated = args
            attempt_id = self.next_attempt_id
            self.next_attempt_id += 1
            attempt = {
                "attempt_id": attempt_id,
                "order_id": str(order_id),
                "kind": str(kind),
                "idempotency_key": str(key),
                "status": "pending",
                "error": "",
                "receipt_json": None,
                "created_at": _as_dt(created),
                "updated_at": _as_dt(updated),
            }
            self.attempts[attempt_id] = attempt
            return [self.attempt_row(attempt)]
        if sql.startswith("UPDATE effect_attempts SET status"):
            status, error, receipt_json, updated, attempt_id = args
            attempt = self.attempts.get(int(attempt_id))
            if attempt is None or attempt["status"] != "pending":
                return []
            attempt["status"] = str(status)
            attempt["error"] = str(error)
            attempt["receipt_json"] = receipt_json
            attempt["updated_at"] = _as_dt(updated)
            return [self.attempt_row(attempt)]
        if sql.startswith(
            "SELECT attempt_id, order_id, kind, idempotency_key, status, error, "
            "receipt_json, created_at, updated_at FROM effect_attempts "
            "WHERE order_id = %s AND kind = %s ORDER BY attempt_id"
        ):
            rows = [
                self.attempt_row(attempt)
                for attempt in self.attempts.values()
                if attempt["order_id"] == str(args[0])
                and attempt["kind"] == str(args[1])
            ]
            rows.sort(key=lambda row: row[0])
            return rows
        if sql.startswith(
            "SELECT 1 FROM effect_attempts WHERE order_id = %s "
            "AND kind = %s AND status = 'pending' LIMIT 1"
        ):
            exists = any(
                attempt["order_id"] == str(args[0])
                and attempt["kind"] == str(args[1])
                and attempt["status"] == "pending"
                for attempt in self.attempts.values()
            )
            return [(1,)] if exists else []
        if sql.startswith(
            "DELETE FROM effect_attempts WHERE order_id = %s AND kind = %s"
        ):
            for attempt_id, attempt in list(self.attempts.items()):
                if attempt["order_id"] == str(args[0]) and attempt["kind"] == str(
                    args[1]
                ):
                    del self.attempts[attempt_id]
            return []
        if sql.startswith(
            "DELETE FROM effect_intents WHERE order_id = %s AND kind = %s"
        ):
            self.intents.pop((str(args[0]), str(args[1])), None)
            return []
        raise AssertionError(f"unexpected SQL: {sql} {args!r}")


def _install_fake_psycopg(monkeypatch: pytest.MonkeyPatch, state: _PgState) -> None:
    class FakeCursor:
        def __init__(self) -> None:
            self.rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            state.raw_executed.append((sql, tuple(args)))
            normalized = _legacy_sql(sql)
            self.rows = state.handle(normalized, tuple(args))
            state.executed.append((normalized, tuple(args)))

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self.rows)

        def fetchone(self) -> tuple[Any, ...] | None:
            return self.rows[0] if self.rows else None

        def close(self) -> None:
            return None

    class FakeConnection:
        @classmethod
        def connect(cls, dsn: str) -> FakeConnection:
            del dsn
            state.connects += 1
            return cls()

        def cursor(self) -> FakeCursor:
            return FakeCursor()

        def commit(self) -> None:
            state.commits += 1

        def rollback(self) -> None:
            state.rollbacks += 1

        def close(self) -> None:
            state.closes += 1

    psycopg = types.ModuleType("psycopg")
    psycopg.connect = FakeConnection.connect  # type: ignore[attr-defined]
    psycopg.Error = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)


def test_postgres_ledger_lifecycle_uses_schema_and_advisory_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _PgState()
    _install_fake_psycopg(monkeypatch, state)
    with PostgresEffectLedger("postgresql://test/db") as ledger:
        raw = [sql for sql, _ in state.raw_executed]
        assert any('"reactifact"."effect_intents"' in sql for sql in raw)
        assert any('"reactifact"."effect_ledger_migrations"' in sql for sql in raw)
        assert state.migrations == {m.version for m in POSTGRES_LEDGER_MIGRATIONS}
        assert ledger.apply_migrations() == []

        first, created = ledger.reserve_intent(
            "ORD-1042", payload={"amount": "89.00", "currency": "USD"}
        )
        assert created
        assert first.idempotency_key == "refund:ORD-1042"
        assert first.payload["currency"] == "USD"
        assert first.created_at == "2026-01-01 12:00:00"
        second, created_again = ledger.reserve_intent(
            "ORD-1042", payload={"amount": "999.00"}
        )
        assert not created_again
        assert second == first
        assert ledger.get_intent("ORD-1042") == first
        assert ledger.get_intent("ORD-missing") is None
        assert ("refund:ORD-1042",) in [
            args for sql, args in state.executed if "pg_advisory_xact_lock" in sql
        ]
        assert ("3000ms",) in [
            args for sql, args in state.executed if "set_config('lock_timeout'" in sql
        ]

        attempt = ledger.start_attempt("ORD-1042")
        assert attempt.attempt_id == 1
        assert attempt.status == "pending"
        assert ledger.attempts("ORD-1042") == [attempt]
        finished = ledger.finish_attempt(
            attempt.attempt_id, status="succeeded", receipt={"id": "re-1"}
        )
        assert finished.status == "succeeded"
        assert finished.receipt == {"id": "re-1"}
        assert ledger.get_intent("ORD-1042").status is IntentStatus.PENDING
        settled = ledger.settle_intent("ORD-1042", status="succeeded")
        assert settled.status is IntentStatus.SUCCEEDED
        assert ledger.settle_intent("ORD-1042", status="succeeded") == settled
        with pytest.raises(EffectOperationLocked):
            ledger.start_attempt("ORD-1042")
        with pytest.raises(ValueError, match="cannot transition"):
            ledger.settle_intent("ORD-1042", status="failed")
        with pytest.raises(ValueError, match="call reserve_intent"):
            ledger.start_attempt("ORD-missing")
        with pytest.raises(ValueError, match="already finished"):
            ledger.finish_attempt(attempt.attempt_id, status="failed")
    assert state.closes == state.connects
    assert state.commits > 0

    # Explicit schema and legacy search_path both qualify/leave SQL accordingly.
    state2 = _PgState()
    _install_fake_psycopg(monkeypatch, state2)
    with PostgresEffectLedger("postgresql://test/db", schema="public"):
        assert any('"public"."effect_intents"' in sql for sql, _ in state2.raw_executed)
    state3 = _PgState()
    _install_fake_psycopg(monkeypatch, state3)
    with PostgresEffectLedger("postgresql://test/db", schema=None):
        assert not any(
            '"reactifact"."effect_intents"' in sql for sql, _ in state3.raw_executed
        )
    with pytest.raises(ValueError, match="simple identifier"):
        PostgresEffectLedger("postgresql://test/db", schema="bad-name")


def test_postgres_ledger_lock_timeout_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _PgState()
    _install_fake_psycopg(monkeypatch, state)
    ledger = PostgresEffectLedger("postgresql://test/db")
    try:
        state.lock_timeout_error = LockNotAvailable("canceling statement: lock timeout")
        with pytest.raises(EffectLockTimeout, match="lock timed out"):
            ledger.reserve_intent("ORD-locked", lock_timeout=0.05)
        assert state.rollbacks == 1
        state.lock_timeout_error = None
        intent, created = ledger.reserve_intent("ORD-locked", lock_timeout=0.05)
        assert created and intent.order_id == "ORD-locked"
    finally:
        ledger.close()


def test_postgres_ledger_reconcile_pending_is_deterministic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _PgState()
    _install_fake_psycopg(monkeypatch, state)
    with PostgresEffectLedger("postgresql://test/db") as ledger:
        for order in ("ORD-3", "ORD-1", "ORD-2"):
            ledger.reserve_intent(order)
        ledger.settle_intent("ORD-1", status="succeeded")
        calls: list[str] = []

        def resolver(intent: Any) -> str:
            calls.append(str(intent.order_id))
            if str(intent.order_id) == "ORD-2":
                return "keep"
            if str(intent.order_id) == "ORD-3":
                raise RuntimeError("external timeout")
            return "succeeded"

        assert ledger.reconcile_pending(resolver) == []  # type: ignore[arg-type]
        assert calls == ["ORD-2", "ORD-3"]
        assert ledger.get_intent("ORD-3").status is IntentStatus.PENDING

        def resolver_failed(intent: Any) -> str:
            return "failed"

        settled = ledger.reconcile_pending(resolver_failed)  # type: ignore[arg-type]
        assert [intent.order_id for intent in settled] == ["ORD-2", "ORD-3"]


def test_postgres_ledger_prune_matches_sqlite_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _PgState()
    _install_fake_psycopg(monkeypatch, state)
    with PostgresEffectLedger("postgresql://test/db") as ledger:
        ledger.reserve_intent("ORD-open")
        for order in ("ORD-a", "ORD-b", "ORD-c", "ORD-d"):
            ledger.reserve_intent(order)
            attempt = ledger.start_attempt(order)
            ledger.finish_attempt(attempt.attempt_id, status="succeeded")
            ledger.settle_intent(order, status="succeeded")
        ledger.settle_intent("ORD-c", status="compensated")

        future = datetime(2026, 2, 1, 12, 0, 0, tzinfo=UTC)
        report = ledger.prune(
            max_age_days=7,
            dry_run=True,
            protected_keys={"refund:ORD-d"},
            absolute_limit=10,
            max_fraction=0.5,
            now=future,
        )
        assert report.dry_run
        assert report.total_rows == 5
        assert report.candidate_count == 3
        assert report.deletion_cap == min(10, int(5 * 0.5))
        assert report.selected_count == 2
        assert report.deleted_count == 0
        refused = {item["key"]: item["reason"] for item in report.refused}
        assert refused == {
            "refund:ORD-open": "open_reconciler",
            "refund:ORD-d": "protected_key",
        }
        assert [item["key"] for item in report.selected] == [
            "refund:ORD-a",
            "refund:ORD-b",
        ]
        assert report.digest
        assert report.db_now == "2026-02-01 12:00:00"
        applied = ledger.prune(
            max_age_days=7,
            dry_run=False,
            protected_keys={"refund:ORD-d"},
            absolute_limit=10,
            max_fraction=0.5,
            now=future,
        )
        assert applied.deleted_count == 2
        assert ledger.get_intent("ORD-a") is None
        assert ledger.get_intent("ORD-b") is None
        assert ledger.get_intent("ORD-c") is not None
        assert ledger.get_intent("ORD-open") is not None
        assert ledger.get_intent("ORD-d") is not None


def test_postgres_ledger_migrations_helpers_and_pre_release_adoption() -> None:
    assert "WHERE kind = 'refund'" in POSTGRES_LEDGER_DDL
    assert "pg_advisory_xact_lock" in POSTGRES_LEDGER_DDL
    assert postgres_ledger_ddl(None) == POSTGRES_LEDGER_DDL
    qualified = postgres_ledger_ddl("reactifact")
    assert 'CREATE TABLE IF NOT EXISTS "reactifact"."effect_intents"' in qualified
    assert 'REFERENCES "reactifact"."effect_intents" (order_id, kind)' in qualified
    with pytest.raises(ValueError, match="simple identifier"):
        postgres_ledger_ddl("bad-name")

    class MigrationCursor:
        def __init__(self, state: _PgState) -> None:
            self.state = state
            self.rows: list[tuple[Any, ...]] = []
            self.executed: list[tuple[str, tuple[Any, ...]]] = []

        def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            self.executed.append((sql, tuple(args)))
            normalized = _legacy_sql(sql)
            if normalized.startswith("SELECT c.relname"):
                # Pre-release tables already exist; migration adopts them.
                self.rows = [("effect_intents",), ("effect_attempts",)]
            elif normalized.startswith("SELECT 1 FROM pg_namespace"):
                self.rows = [("1",)]
            elif normalized.startswith("SELECT version FROM effect_ledger_migrations"):
                self.rows = [(v,) for v in sorted(self.state.migrations)]
            elif normalized.startswith("INSERT INTO effect_ledger_migrations"):
                self.state.migrations.add(str(args[0]))
                self.rows = []
            else:
                self.rows = []

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self.rows)

        def fetchone(self) -> tuple[Any, ...] | None:
            return self.rows[0] if self.rows else None

    state = _PgState()
    cursor = MigrationCursor(state)
    applied = apply_postgres_ledger_migrations(cursor, schema="reactifact")
    assert applied == ["0001_initial", "0002_attempt_outcomes"]
    assert state.migrations == {"0001_initial", "0002_attempt_outcomes"}
    assert any(
        "ADD COLUMN IF NOT EXISTS receipt_json" in sql for sql, _ in cursor.executed
    )
    assert any(
        'CREATE TABLE IF NOT EXISTS "reactifact"."effect_intents"' in sql
        for sql, _ in cursor.executed
    )
    assert any(
        'INSERT INTO "reactifact"."effect_ledger_migrations"' in sql
        for sql, _ in cursor.executed
    )
    assert apply_postgres_ledger_migrations(cursor, schema="reactifact") == []


@pytest.mark.skipif(not os.environ.get("TEST_PG_DSN"), reason="TEST_PG_DSN not set")
def test_postgres_effect_ledger_real_database() -> None:
    pytest.importorskip("psycopg")
    dsn = os.environ["TEST_PG_DSN"]
    order_id = f"ORD-pg-{datetime.now(UTC).timestamp():.0f}"
    with PostgresEffectLedger(dsn) as ledger:
        intent, created = ledger.reserve_intent(order_id, payload={"currency": "USD"})
        assert created and intent.idempotency_key == f"refund:{order_id}"
        attempt = ledger.start_attempt(order_id)
        assert ledger.finish_attempt(attempt.attempt_id, status="succeeded").status == (
            "succeeded"
        )
        assert ledger.settle_intent(order_id, status="succeeded").status is (
            IntentStatus.SUCCEEDED
        )
