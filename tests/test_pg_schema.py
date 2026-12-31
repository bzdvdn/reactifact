"""Shared PostgreSQL schema qualification and legacy-table guard."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from reactifact._pg_schema import (
    DEFAULT_PG_SCHEMA,
    prepare_pg_schema,
    prepare_pg_schema_async,
    qualify_pg_sql,
    validate_pg_schema,
)


class _Cursor:
    def __init__(self, responses: dict[str, list[tuple[Any, ...]]] | None = None):
        self.responses = responses or {}
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self._rows: list[tuple[Any, ...]] = []

    def _respond(self, sql: str) -> list[tuple[Any, ...]]:
        for prefix, rows in self.responses.items():
            if sql.startswith(prefix):
                return list(rows)
        return []

    async def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        self.executed.append((sql, tuple(args)))
        if "permission denied" in sql:
            raise RuntimeError("permission denied for database")
        self._rows = self._respond(sql)

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class _SyncCursor:
    def __init__(self, responses: dict[str, list[tuple[Any, ...]]] | None = None):
        self._inner = _Cursor(responses)

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        self._inner.executed.append((sql, tuple(args)))
        if "permission denied" in sql:
            raise RuntimeError("permission denied for database")
        self._inner._rows = self._inner._respond(sql)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._inner._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._inner._rows[0] if self._inner._rows else None

    @property
    def executed(self) -> list[tuple[str, tuple[Any, ...]]]:
        return self._inner.executed


def test_schema_validation_and_qualification() -> None:
    assert DEFAULT_PG_SCHEMA == "reactifact"
    assert validate_pg_schema(None) is None
    assert validate_pg_schema("reactifact") == "reactifact"
    assert validate_pg_schema("_custom_1") == "_custom_1"
    for bad in ("", "bad-schema", "a.b", "foo bar", 'x"'):  # noqa: B018
        with pytest.raises(ValueError, match="simple identifier"):
            validate_pg_schema(bad)

    sql = (
        "CREATE TABLE IF NOT EXISTS runs (id TEXT);\n"
        "ALTER TABLE runs ADD COLUMN IF NOT EXISTS x TEXT;\n"
        "CREATE INDEX IF NOT EXISTS idx_runs ON runs(id);\n"
        "INSERT INTO tags (name) VALUES (%s);\n"
        "SELECT * FROM runs r JOIN run_tags rt ON rt.run_id = runs.id "
        "WHERE tags = %s;\n"
        "DELETE FROM spans WHERE run_id = %s"
    )
    qualified = qualify_pg_sql(sql, "reactifact", ("runs", "spans", "tags", "run_tags"))
    assert 'CREATE TABLE IF NOT EXISTS "reactifact"."runs"' in qualified
    assert 'ALTER TABLE "reactifact"."runs"' in qualified
    assert 'ON "reactifact"."runs"(id)' in qualified
    assert 'INSERT INTO "reactifact"."tags"' in qualified
    assert 'FROM "reactifact"."runs" r' in qualified
    assert 'JOIN "reactifact"."run_tags" rt' in qualified
    assert 'DELETE FROM "reactifact"."spans"' in qualified
    # Column references and filter values are untouched.
    assert "rt.run_id = runs.id" in qualified
    assert "WHERE tags = %s" in qualified
    assert qualify_pg_sql(sql, None, ("runs", "spans", "tags", "run_tags")) == sql
    assert qualify_pg_sql(sql, "public", ()) == sql


def test_prepare_creates_missing_schema_and_skips_when_present() -> None:
    created = _Cursor(
        {
            "SELECT c.relname": [],
            "SELECT 1 FROM pg_namespace": [],
        }
    )
    asyncio.run(
        prepare_pg_schema_async(created, schema="reactifact", tables=("runs", "spans"))
    )
    assert any(
        sql == 'CREATE SCHEMA IF NOT EXISTS "reactifact"' for sql, _ in created.executed
    )

    present = _Cursor(
        {
            "SELECT c.relname": [("runs",)],
            "SELECT 1 FROM pg_namespace": [("1",)],
        }
    )
    asyncio.run(
        prepare_pg_schema_async(
            present,
            schema="reactifact",
            tables=("runs", "spans"),
            legacy_tables=("runs",),
        )
    )
    assert not any(
        sql.startswith("CREATE SCHEMA") or sql == "SELECT current_schema()"
        for sql, _ in present.executed
    )

    sync = _SyncCursor(
        {
            "SELECT c.relname": [],
            "SELECT 1 FROM pg_namespace": [],
        }
    )
    prepare_pg_schema(sync, schema="reactifact", tables=("knowledge_jobs",))
    assert any(
        sql == 'CREATE SCHEMA IF NOT EXISTS "reactifact"' for sql, _ in sync.executed
    )


def test_prepare_rejects_legacy_tables_in_current_schema() -> None:
    rows = {
        "SELECT c.relname": [],
        "SELECT current_schema()": [("public",)],
    }
    cursor = _Cursor(rows)
    original_execute = cursor.execute

    async def execute(sql: str, args: tuple[Any, ...] = ()) -> None:
        await original_execute(sql, args)
        if sql == "SELECT current_schema()":
            cursor._rows = [("public",)]
        elif sql.startswith("SELECT c.relname") and args and args[0] == "public":
            cursor._rows = [("runs",), ("spans",)]

    cursor.execute = execute  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="existing reactifact tables"):
        asyncio.run(
            prepare_pg_schema_async(
                cursor,
                schema="reactifact",
                tables=("runs", "spans"),
                legacy_tables=("runs", "spans"),
            )
        )
    assert any(
        sql.startswith("SELECT c.relname") and args[0] == "public"
        for sql, args in cursor.executed
    )
    assert not any(sql.startswith("CREATE SCHEMA") for sql, _ in cursor.executed)

    sync_cursor = _SyncCursor(rows)
    original_sync_execute = sync_cursor.execute

    def sync_execute(sql: str, args: tuple[Any, ...] = ()) -> None:
        original_sync_execute(sql, args)
        if sql == "SELECT current_schema()":
            sync_cursor._inner._rows = [("public",)]
        elif sql.startswith("SELECT c.relname") and args and args[0] == "public":
            sync_cursor._inner._rows = [("runs",), ("spans",)]

    sync_cursor.execute = sync_execute  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="schema='public'"):
        prepare_pg_schema(
            sync_cursor,
            schema="reactifact",
            tables=("runs", "spans"),
            legacy_tables=("runs", "spans"),
        )


def test_prepare_custom_schema_ignores_legacy_tables_in_default_schema() -> None:
    cursor = _Cursor(
        {
            "SELECT c.relname": [],
            "SELECT 1 FROM pg_namespace": [],
        }
    )
    original_execute = cursor.execute

    async def execute(sql: str, args: tuple[Any, ...] = ()) -> None:
        await original_execute(sql, args)
        if sql == "SELECT current_schema()":
            cursor._rows = [("reactifact",)]
        elif sql.startswith("SELECT c.relname") and args and args[0] == "reactifact":
            cursor._rows = [("runs",), ("spans",)]

    cursor.execute = execute  # type: ignore[method-assign]
    asyncio.run(
        prepare_pg_schema_async(
            cursor,
            schema="tenant_analytics",
            tables=("runs", "spans"),
            legacy_tables=("runs", "spans"),
        )
    )
    assert not any(sql == "SELECT current_schema()" for sql, _ in cursor.executed)
    assert any(
        sql == 'CREATE SCHEMA IF NOT EXISTS "tenant_analytics"'
        for sql, _ in cursor.executed
    )


def test_prepare_schema_permission_error_is_actionable() -> None:
    cursor = _Cursor(
        {
            "SELECT c.relname": [],
            "SELECT 1 FROM pg_namespace": [],
        }
    )
    original_execute = cursor.execute

    async def execute(sql: str, args: tuple[Any, ...] = ()) -> None:
        if sql.startswith("CREATE SCHEMA"):
            raise RuntimeError("permission denied for database")
        await original_execute(sql, args)

    cursor.execute = execute  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="could not be created") as excinfo:
        asyncio.run(
            prepare_pg_schema_async(cursor, schema="reactifact", tables=("runs",))
        )
    assert "schema='public'" in str(excinfo.value)


def test_postgres_job_ledger_uses_reactifact_schema_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    statements: list[str] = []

    class FakeCursor:
        def __init__(self) -> None:
            self._rows: list[tuple[Any, ...]] = []

        def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
            statements.append(sql)
            if sql == "SELECT current_schema()":
                self._rows = [("public",)]
            elif sql.startswith("SELECT c.relname") and args and args[0] == "public":
                self._rows = []
            else:
                self._rows = []

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self._rows)

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._rows[0] if self._rows else None

        def close(self) -> None:
            return None

    class FakeConnection:
        def cursor(self) -> FakeCursor:
            return FakeCursor()

        def commit(self) -> None:
            return None

        def close(self) -> None:
            return None

    pg = types.ModuleType("psycopg")
    pg.connect = lambda dsn: FakeConnection()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", pg)
    import reactifact._extras as extras

    monkeypatch.setattr(extras, "require_extra", lambda *args: pg)
    from reactifact.knowledge import PostgresJobLedger

    ledger = PostgresJobLedger("postgresql://test/db")
    assert any(
        'CREATE TABLE IF NOT EXISTS "reactifact"."knowledge_jobs"' in sql
        for sql in statements
    )
    assert any('ON "reactifact"."knowledge_jobs"' in sql for sql in statements)
    assert 'FROM "reactifact"."knowledge_jobs"' in ledger._sql(
        "SELECT id FROM knowledge_jobs"
    )
