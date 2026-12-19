"""Trace retention: max_runs, TTL, protected failures and tagged runs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from reactifact.tracing import RetentionPolicy, RunTrace, TraceStore


def _trace(run_id: str, *, days_ago: float = 0, outcome: str = "completed"):
    return RunTrace(
        id=run_id,
        outcome=outcome,
        started_at=datetime.now(UTC) - timedelta(days=days_ago),
        duration_ms=1.0,
    )


def _store(tmp_path, policy: RetentionPolicy) -> TraceStore:
    return TraceStore(str(tmp_path / "t.db"), retention=policy)


def _export(store: TraceStore, *traces: RunTrace) -> None:
    for trace in traces:
        asyncio.run(store.export(trace))


def _ids(store: TraceStore) -> set[str]:
    return {item["id"] for item in asyncio.run(store.query(limit=100))["items"]}


def test_max_runs_keeps_the_newest(tmp_path):
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    _export(store, _trace("old", days_ago=2), _trace("new", days_ago=0))
    assert asyncio.run(store.prune(keep=1)) == 1
    assert _ids(store) == {"new"}
    store.close()


def test_ttl_removes_old_runs(tmp_path):
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    _export(store, _trace("old", days_ago=30), _trace("new", days_ago=1))
    store.retention = RetentionPolicy(max_runs=None, max_age_days=7)
    assert asyncio.run(store.prune()) == 1
    assert _ids(store) == {"new"}
    store.close()


def test_failed_runs_are_protected(tmp_path):
    store = _store(
        tmp_path, RetentionPolicy(max_runs=None, max_age_days=1, keep_failed=True)
    )
    _export(store, _trace("bad", days_ago=30, outcome="failed"))
    assert asyncio.run(store.prune()) == 0
    assert _ids(store) == {"bad"}
    store.close()


def test_tagged_runs_are_protected(tmp_path):
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    _export(store, _trace("incident", days_ago=30), _trace("normal", days_ago=30))
    asyncio.run(store.tag_runs(["incident"], "incident"))
    store.retention = RetentionPolicy(
        max_runs=None, max_age_days=1, keep_tags=frozenset({"incident"})
    )
    assert asyncio.run(store.prune()) == 1
    assert _ids(store) == {"incident"}
    store.close()


def test_dry_run_reports_without_deleting(tmp_path):
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    _export(store, _trace("a"), _trace("b"))
    assert asyncio.run(store.prune(keep=1, dry_run=True)) == 1
    assert _ids(store) == {"a", "b"}
    store.close()


def test_cli_prune_dry_run_and_real(tmp_path, capsys):
    from reactifact.cli import main

    path = str(tmp_path / "cli.db")
    store = TraceStore(path, retention=RetentionPolicy(max_runs=None))
    _export(store, _trace("old", days_ago=2), _trace("new"))
    store.close()

    assert main(["traces", "prune", path, "--keep", "1", "--dry-run"]) == 0
    assert "would delete 1" in capsys.readouterr().out
    store = TraceStore(path, retention=RetentionPolicy(max_runs=None))
    assert _ids(store) == {"old", "new"}
    store.close()

    assert main(["traces", "prune", path, "--keep", "1"]) == 0
    store = TraceStore(path, retention=RetentionPolicy(max_runs=None))
    assert _ids(store) == {"new"}
    store.close()


def test_scoped_fast_path_prune_only_touches_its_scope(tmp_path):
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    from reactifact.tracing import RunTrace

    for rid, scope, days in [
        ("a1", "ws-a", 3),
        ("a2", "ws-a", 2),
        ("a3", "ws-a", 1),
        ("b1", "ws-b", 2),
        ("b2", "ws-b", 1),
    ]:
        store._export_sync(  # test the sync core directly for scope setup
            RunTrace(
                id=rid,
                scope=scope,
                outcome="completed",
                started_at=datetime.now(UTC) - timedelta(days=days),
                duration_ms=1.0,
            )
        )
    store.retention = RetentionPolicy(max_runs=1)
    # Only ws-a is scoped: its newest (a3) stays, older ws-a rows go; ws-b intact.
    removed = asyncio.run(store.prune(scope="ws-a"))
    assert removed == 2
    remaining = {
        row[0] for row in store._conn.execute("SELECT id FROM runs").fetchall()
    }
    assert remaining == {"a3", "b1", "b2"}
    store.close()


def test_fast_path_unions_ttl_and_run_cap(tmp_path):
    now = datetime.now(UTC)
    store = _store(tmp_path, RetentionPolicy(max_runs=None))
    for rid, age_hours in [("ancient", 72), ("mid", 2), ("recent", 1)]:
        store._export_sync(
            RunTrace(
                id=rid,
                outcome="completed",
                started_at=now - timedelta(hours=age_hours),
                duration_ms=1.0,
            )
        )
    store.retention = RetentionPolicy(max_runs=1, max_age_days=1)
    assert asyncio.run(store.prune()) == 2
    remaining = {
        row[0] for row in store._conn.execute("SELECT id FROM runs").fetchall()
    }
    assert remaining == {"recent"}
    store.close()
