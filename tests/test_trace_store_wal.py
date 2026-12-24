"""TraceStore SQLite durability/concurrency defaults."""

from __future__ import annotations

from pathlib import Path

from reactifact.tracing import TraceStore


def test_trace_store_uses_wal_for_file_databases(tmp_path: Path) -> None:
    path = tmp_path / "traces.db"
    store = TraceStore(str(path))
    try:
        mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        store.close()
