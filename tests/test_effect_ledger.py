"""Business-key effect ledger helpers: intent, attempts, reconcile, pruning."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from reactifact.recipes import (
    POSTGRES_LEDGER_DDL,
    EffectLedger,
    EffectLockTimeout,
    EffectOperationLocked,
    IntentStatus,
)


def test_intent_is_business_keyed_immutable_and_attempts_are_separate(
    tmp_path: Path,
) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:
        first, created = ledger.reserve_intent(
            "ORD-1042", payload={"amount": "89.00", "currency": "USD"}
        )
        assert created
        assert first.order_id == "ORD-1042"
        assert first.kind == "refund"
        assert first.idempotency_key == "refund:ORD-1042"
        assert first.payload["currency"] == "USD"

        second, created_again = ledger.reserve_intent(
            "ORD-1042", payload={"amount": "999.00", "currency": "EUR"}
        )
        assert not created_again
        assert second == first
        assert ledger.get_intent("ORD-1042") == first
        assert ledger.get_intent("ORD-9999") is None

        attempt = ledger.start_attempt("ORD-1042")
        assert attempt.attempt_id == 1
        assert attempt.status == "pending"
        assert attempt.idempotency_key == "refund:ORD-1042"
        assert ledger.attempts("ORD-1042") == [attempt]

        finished = ledger.finish_attempt(attempt.attempt_id, status="succeeded")
        assert finished.status == "succeeded"
        assert finished.receipt is None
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


def test_concurrent_reservations_share_one_business_identity(
    tmp_path: Path,
) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:

        def reserve(_: int) -> tuple[str, bool]:
            intent, created = ledger.reserve_intent("ORD-race")
            return intent.idempotency_key, created

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reserve, range(16)))
        assert {key for key, _ in results} == {"refund:ORD-race"}
        assert sum(1 for _, created in results if created) == 1
        assert len(ledger.pending_intents(kind="refund")) == 1


def test_reconcile_pending_is_deterministic_and_keeps_unknown(tmp_path: Path) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:
        for order in ("ORD-3", "ORD-1", "ORD-2"):
            ledger.reserve_intent(order)
        ledger.settle_intent("ORD-1", status="succeeded")
        calls: list[str] = []

        def resolver(intent: object) -> str:
            order_id = str(intent.order_id)
            calls.append(order_id)
            if order_id == "ORD-2":
                return "keep"
            if order_id == "ORD-3":
                raise RuntimeError("external timeout")
            return "succeeded"

        settled = ledger.reconcile_pending(resolver)  # type: ignore[arg-type]
        assert calls == ["ORD-2", "ORD-3"]  # sorted, pending only
        assert settled == []
        assert ledger.get_intent("ORD-3").status is IntentStatus.PENDING

        def resolver_ok(intent: object) -> str:
            return "failed"

        settled = ledger.reconcile_pending(resolver_ok)  # type: ignore[arg-type]
        assert [intent.order_id for intent in settled] == ["ORD-2", "ORD-3"]
        assert ledger.get_intent("ORD-2").status is IntentStatus.FAILED
        assert ledger.get_intent("ORD-3").status is IntentStatus.FAILED


def test_prune_uses_db_time_caps_refuses_open_and_reports_digest(
    tmp_path: Path,
) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:
        ledger.reserve_intent("ORD-open")
        for order in ("ORD-a", "ORD-b", "ORD-c", "ORD-d"):
            ledger.reserve_intent(order)
            attempt = ledger.start_attempt(order)
            ledger.finish_attempt(attempt.attempt_id, status="succeeded")
            ledger.settle_intent(order, status="succeeded")
        ledger.settle_intent("ORD-c", status="compensated")

        future = datetime.now(UTC) + timedelta(days=30)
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
        assert report.deletion_cap == 2  # min(10, floor(5 * 0.5))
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
        assert report.db_now == future.strftime("%Y-%m-%d %H:%M:%S")
        assert ledger.get_intent("ORD-a") is not None

        other = ledger.prune(
            max_age_days=7,
            dry_run=True,
            protected_keys={"refund:ORD-d"},
            absolute_limit=10,
            max_fraction=0.5,
            now=future + timedelta(seconds=1),
        )
        assert other.digest != report.digest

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
        assert "effect_intents" in POSTGRES_LEDGER_DDL
        assert "WHERE kind = 'refund'" in POSTGRES_LEDGER_DDL
        assert "pg_advisory_xact_lock" in POSTGRES_LEDGER_DDL


def test_prune_refuses_intent_with_pending_attempt(tmp_path: Path) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:
        ledger.reserve_intent("ORD-pending")
        ledger.start_attempt("ORD-pending")
        report = ledger.prune(
            max_age_days=0,
            now=datetime.now(UTC) + timedelta(days=10),
        )
        assert report.refused == [
            {"key": "refund:ORD-pending", "reason": "open_reconciler"}
        ]
        # A settled-looking intent with an unfinished attempt is still refused.
        with ledger._lock:
            ledger._conn.execute(
                "UPDATE effect_intents SET status = 'failed' WHERE order_id = ?",
                ("ORD-pending",),
            )
            ledger._conn.commit()
        report = ledger.prune(
            max_age_days=0,
            now=datetime.now(UTC) + timedelta(days=10),
        )
        assert report.refused == [
            {"key": "refund:ORD-pending", "reason": "open_attempt"}
        ]


def test_ledger_lock_timeout_is_retryable(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    first = EffectLedger(path)
    second = EffectLedger(path)
    try:
        first._conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(EffectLockTimeout, match="lock timed out"):
            second.reserve_intent("ORD-locked", lock_timeout=0.01)
        first._conn.rollback()
        intent, created = second.reserve_intent("ORD-locked", lock_timeout=0.01)
        assert created and intent.order_id == "ORD-locked"
    finally:
        first.close()
        second.close()


def test_attempt_records_unknown_outcome_and_receipt(tmp_path: Path) -> None:
    with EffectLedger(tmp_path / "ledger.db") as ledger:
        intent, _ = ledger.reserve_intent("ORD-unknown")
        attempt = ledger.start_attempt("ORD-unknown")
        finished = ledger.finish_attempt(
            attempt.attempt_id,
            status="unknown",
            error="timeout after send",
            receipt={"provider_request_id": "req-42"},
        )
        assert finished.status == "unknown"
        assert finished.error == "timeout after send"
        assert finished.receipt == {"provider_request_id": "req-42"}
        assert finished.idempotency_key == intent.idempotency_key
        assert ledger.get_intent("ORD-unknown").status is IntentStatus.PENDING
        fetched = ledger.attempts("ORD-unknown")[0]
        assert fetched.receipt == {"provider_request_id": "req-42"}


def test_sqlite_ledger_adopts_pre_receipt_schema(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE effect_intents (
            order_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (order_id, kind)
        );
        CREATE TABLE effect_attempts (
            attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (order_id, kind)
                REFERENCES effect_intents (order_id, kind)
        );
        INSERT INTO effect_intents
            (order_id, kind, idempotency_key, status, payload_json, created_at, updated_at)
            VALUES ('ORD-old', 'refund', 'refund:ORD-old', 'pending', '{}',
                    '2026-01-01 00:00:00', '2026-01-01 00:00:00');
        INSERT INTO effect_attempts
            (order_id, kind, idempotency_key, status, error, created_at, updated_at)
            VALUES ('ORD-old', 'refund', 'refund:ORD-old', 'failed', 'boom',
                    '2026-01-01 00:00:00', '2026-01-01 00:00:00');
        """
    )
    conn.close()
    with EffectLedger(path) as ledger:
        attempt = ledger.attempts("ORD-old")[0]
        assert attempt.status == "failed"
        assert attempt.receipt is None
        new = ledger.start_attempt("ORD-old")
        finished = ledger.finish_attempt(
            new.attempt_id, status="unknown", receipt={"id": "r1"}
        )
        assert finished.receipt == {"id": "r1"}
