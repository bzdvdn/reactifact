"""PostgreSQL schema qualification and legacy-schema guard for built-in stores.

The built-in PostgreSQL stores share one default namespace, ``reactifact``, so
their tables (``runs``, ``spans``, ``kv_entries``, ...) do not land in a shared
application's ``public`` schema by accident. Set ``schema=None`` to keep the old
unqualified/search_path behaviour, or pass ``schema="public"`` explicitly.

Before an empty default ``reactifact`` schema is populated, the guard checks
the connection's legacy ``current_schema()`` for the old tables and refuses to
silently hide existing data. The error tells the caller to select the legacy
schema or move the tables.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

#: Default PostgreSQL namespace for tables owned by reactifact.
DEFAULT_PG_SCHEMA = "reactifact"

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_pg_schema(schema: str | None) -> str | None:
    """Validate an optional PostgreSQL schema name (simple identifier only)."""
    if schema is None:
        return None
    if not isinstance(schema, str) or not _IDENTIFIER_RE.fullmatch(schema):
        raise ValueError(
            "PostgreSQL schema must be a simple identifier "
            f"([A-Za-z_][A-Za-z0-9_]*), got {schema!r}"
        )
    return schema


def _qualified(schema: str, table: str) -> str:
    return f'"{schema}"."{table}"'


def qualify_pg_sql(sql: str, schema: str | None, tables: Sequence[str]) -> str:
    """Qualify known table names in ``sql`` with ``schema``.

    ``schema=None`` leaves the SQL untouched (legacy search_path mode). Only
    table positions after standard SQL keywords are rewritten so column names,
    aliases and string literals are not touched.
    """
    if schema is None or not tables:
        return sql
    names = "|".join(
        re.escape(name) for name in sorted(set(tables), key=len, reverse=True)
    )
    keyword_re = re.compile(
        rf"\b(FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+NOT\s+EXISTS)?|REFERENCES)"
        rf"(\s+)({names})\b",
        re.IGNORECASE,
    )
    sql = keyword_re.sub(
        lambda match: (
            f"{match.group(1)}{match.group(2)}{_qualified(schema, match.group(3))}"
        ),
        sql,
    )
    on_re = re.compile(rf"\b(ON)(\s+)({names})\b", re.IGNORECASE)
    return on_re.sub(
        lambda match: (
            f"{match.group(1)}{match.group(2)}{_qualified(schema, match.group(3))}"
        ),
        sql,
    )


def _legacy_error(
    schema: str,
    legacy_schema: str,
    legacy_tables: Sequence[str],
) -> RuntimeError:
    tables = ", ".join(legacy_tables)
    return RuntimeError(
        f"Found existing reactifact tables ({tables}) in PostgreSQL schema "
        f"{legacy_schema!r}, but none in schema {schema!r}. Refusing to create "
        f"an empty schema that would hide existing data. Pass "
        f"schema={legacy_schema!r} to keep using them, or move the tables "
        f"(ALTER TABLE {legacy_schema}.<table> SET SCHEMA {schema}) and retry."
    )


def _schema_error(schema: str, exc: Exception) -> RuntimeError:
    return RuntimeError(
        f"PostgreSQL schema {schema!r} is missing and could not be created: "
        f"{exc}. Create it (CREATE SCHEMA {schema}) or grant CREATE on the "
        "database, or pass a schema the role can use (for example "
        "schema='public' or schema=None for the legacy search_path mode)."
    )


def _table_query(tables: Sequence[str]) -> str:
    return (
        "SELECT c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relname = ANY(%s) "
        "AND c.relkind IN ('r', 'p')"
    )


async def _async_tables(cur: Any, schema: str, tables: Sequence[str]) -> list[str]:
    await cur.execute(_table_query(tables), (schema, list(tables)))
    rows = await cur.fetchall()
    return [str(row[0]) for row in rows]


def _sync_tables(cursor: Any, schema: str, tables: Sequence[str]) -> list[str]:
    cursor.execute(_table_query(tables), (schema, list(tables)))
    rows = cursor.fetchall()
    return [str(row[0]) for row in rows]


async def prepare_pg_schema_async(
    cur: Any,
    *,
    schema: str | None,
    tables: Sequence[str],
    legacy_tables: Sequence[str] = (),
) -> None:
    """Ensure ``schema`` exists and guard against legacy tables in that schema case.

    ``cur`` is an async psycopg cursor (it has ``await execute(...)`` and
    ``await fetchone/fetchall``).
    """
    schema = validate_pg_schema(schema)
    if schema is None:
        return
    existing = await _async_tables(cur, schema, tables)
    if not existing and legacy_tables and schema == DEFAULT_PG_SCHEMA:
        await cur.execute("SELECT current_schema()")
        row = await cur.fetchone()
        legacy_schema = str(row[0]) if row and row[0] else ""
        if legacy_schema and legacy_schema != schema:
            old = await _async_tables(cur, legacy_schema, legacy_tables)
            if set(old) >= set(legacy_tables):
                raise _legacy_error(schema, legacy_schema, legacy_tables)
    await cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
    if await cur.fetchone() is None:
        try:
            await cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        except Exception as exc:  # noqa: BLE001 — add actionable context
            raise _schema_error(schema, exc) from exc


def prepare_pg_schema(
    cursor: Any,
    *,
    schema: str | None,
    tables: Sequence[str],
    legacy_tables: Sequence[str] = (),
) -> None:
    """Synchronous psycopg-cursor variant of `prepare_pg_schema_async`."""
    schema = validate_pg_schema(schema)
    if schema is None:
        return
    existing = _sync_tables(cursor, schema, tables)
    if not existing and legacy_tables and schema == DEFAULT_PG_SCHEMA:
        cursor.execute("SELECT current_schema()")
        row = cursor.fetchone()
        legacy_schema = str(row[0]) if row and row[0] else ""
        if legacy_schema and legacy_schema != schema:
            old = _sync_tables(cursor, legacy_schema, legacy_tables)
            if set(old) >= set(legacy_tables):
                raise _legacy_error(schema, legacy_schema, legacy_tables)
    cursor.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
    if cursor.fetchone() is None:
        try:
            cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        except Exception as exc:  # noqa: BLE001 — add actionable context
            raise _schema_error(schema, exc) from exc


async def prepare_pg_schema_connection_async(
    connection: Any,
    *,
    schema: str | None,
    tables: Sequence[str],
    legacy_tables: Sequence[str] = (),
) -> None:
    """Async-connection variant (psycopg ``connection.execute`` returns a cursor)."""
    schema = validate_pg_schema(schema)
    if schema is None:
        return

    async def fetch_rows(target_schema: str, names: Sequence[str]) -> list[str]:
        cursor = await connection.execute(
            _table_query(names), (target_schema, list(names))
        )
        rows = await cursor.fetchall()
        return [str(row[0]) for row in rows]

    existing = await fetch_rows(schema, tables)
    if not existing and legacy_tables and schema == DEFAULT_PG_SCHEMA:
        cursor = await connection.execute("SELECT current_schema()")
        row = await cursor.fetchone()
        legacy_schema = str(row[0]) if row and row[0] else ""
        if legacy_schema and legacy_schema != schema:
            old = await fetch_rows(legacy_schema, legacy_tables)
            if set(old) >= set(legacy_tables):
                raise _legacy_error(schema, legacy_schema, legacy_tables)
    cursor = await connection.execute(
        "SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)
    )
    if await cursor.fetchone() is None:
        try:
            await connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        except Exception as exc:  # noqa: BLE001 — add actionable context
            raise _schema_error(schema, exc) from exc
