"""Optional full-text archive for expansion and exact document reads.

`DocStore` records fingerprints, not the extracted text; `IndexSource` with
``expand="section"|"document"`` normally re-fetches the source and re-extracts.
That is expensive for API connectors and impossible when the source is no
longer reachable. A `DocumentArchive` keeps the extracted Canonical Content
Tree by source and URI, so an app can resolve citations locally.

It is deliberately opt-in: pass ``archive=`` to `KnowledgePipeline`; the
pipeline writes changed documents and reconciles deleted ones after a
successful run.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from .._pg_schema import (
    DEFAULT_PG_SCHEMA,
    prepare_pg_schema,
    qualify_pg_sql,
    validate_pg_schema,
)
from .chunk import document_text
from .models import Document, Section

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS archived_documents (
        source_id  TEXT NOT NULL,
        uri        TEXT NOT NULL,
        title      TEXT NOT NULL,
        sections   TEXT NOT NULL,
        metadata   TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (source_id, uri)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS archived_documents_uri
        ON archived_documents(uri)
    """,
)


def _migrate_sqlite(connection: sqlite3.Connection) -> None:
    """Add the metadata column to an archive created by 0.38.0."""
    columns = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(archived_documents)")
    }
    if "metadata" not in columns:
        connection.execute(
            "ALTER TABLE archived_documents "
            "ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'"
        )


class DocumentArchive(Protocol):
    """Full extracted documents by ``(source_id, uri)``."""

    async def put(self, source_id: str, document: Document) -> None: ...

    async def get(
        self, uri: str, *, source_id: str | None = None
    ) -> Document | None: ...

    async def list_documents(self, source_id: str | None = None) -> list[Document]: ...

    async def reconcile(self, source_id: str, uris: Collection[str]) -> None: ...

    async def aclose(self) -> None: ...


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class SqliteDocumentArchive:
    """A single-file SQLite archive; zero infrastructure, transactional writes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else self.default_path()
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._ensure_schema()

    @staticmethod
    def default_path() -> Path:
        return Path(".reactifact") / "knowledge" / "documents.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, check_same_thread=False)
        connection.executescript(";".join(_SCHEMA))
        _migrate_sqlite(connection)
        return connection

    def _get_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = self._connect()
        return self._connection

    def _ensure_schema(self) -> None:
        self._get_connection()

    async def put(self, source_id: str, document: Document) -> None:
        await asyncio.to_thread(self._put, source_id, document)

    def _put(self, source_id: str, document: Document) -> None:
        sections = json.dumps(
            [section.model_dump(mode="json") for section in document.sections],
            ensure_ascii=False,
        )
        metadata = json.dumps(document.metadata, ensure_ascii=False, default=str)
        connection = self._get_connection()
        with self._lock, connection:
            connection.execute(
                """
                INSERT INTO archived_documents
                    (source_id, uri, title, sections, metadata, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id, uri) DO UPDATE SET
                    title = excluded.title,
                    sections = excluded.sections,
                    metadata = excluded.metadata,
                    updated_at = excluded.updated_at
                """,
                (
                    source_id,
                    document.uri,
                    document.title,
                    sections,
                    metadata,
                    _now(),
                ),
            )

    async def get(self, uri: str, *, source_id: str | None = None) -> Document | None:
        return await asyncio.to_thread(self._get, uri, source_id)

    def _get(self, uri: str, source_id: str | None) -> Document | None:
        connection = self._get_connection()
        with self._lock:
            if source_id is None:
                row = connection.execute(
                    "SELECT uri, title, sections, metadata "
                    "FROM archived_documents "
                    "WHERE uri = ? ORDER BY source_id LIMIT 1",
                    (uri,),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT uri, title, sections, metadata "
                    "FROM archived_documents "
                    "WHERE source_id = ? AND uri = ?",
                    (source_id, uri),
                ).fetchone()
        return _row_to_document(row) if row is not None else None

    async def get_text(self, uri: str, *, source_id: str | None = None) -> str | None:
        """The archived document's flat text, or `None` when absent."""
        document = await self.get(uri, source_id=source_id)
        return document_text(document) if document is not None else None

    async def list_documents(self, source_id: str | None = None) -> list[Document]:
        return await asyncio.to_thread(self._list, source_id)

    def _list(self, source_id: str | None) -> list[Document]:
        connection = self._get_connection()
        with self._lock:
            if source_id is None:
                rows = connection.execute(
                    "SELECT uri, title, sections, metadata "
                    "FROM archived_documents ORDER BY source_id, uri"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT uri, title, sections, metadata "
                    "FROM archived_documents WHERE source_id = ? ORDER BY uri",
                    (source_id,),
                ).fetchall()
        return [_row_to_document(row) for row in rows]

    async def reconcile(self, source_id: str, uris: Collection[str]) -> None:
        await asyncio.to_thread(self._reconcile, source_id, set(uris))

    def _reconcile(self, source_id: str, uris: set[str]) -> None:
        connection = self._get_connection()
        with self._lock, connection:
            previous = {
                str(row[0])
                for row in connection.execute(
                    "SELECT uri FROM archived_documents WHERE source_id = ?",
                    (source_id,),
                )
            }
            for stale in previous - uris:
                connection.execute(
                    "DELETE FROM archived_documents WHERE source_id = ? AND uri = ?",
                    (source_id, stale),
                )

    async def aclose(self) -> None:
        await asyncio.to_thread(self._close)

    def _close(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            connection.close()


def _row_to_document(row: Sequence[object]) -> Document:
    uri, title, raw_sections, *rest = row
    if isinstance(raw_sections, str):
        try:
            values = json.loads(raw_sections)
        except json.JSONDecodeError:
            values = []
    elif isinstance(raw_sections, list):
        values = raw_sections
    else:
        values = []
    sections = tuple(Section(**item) for item in values if isinstance(item, dict))
    raw_metadata = rest[0] if rest else None
    if isinstance(raw_metadata, str):
        try:
            metadata = json.loads(raw_metadata)
        except json.JSONDecodeError:
            metadata = {}
    elif isinstance(raw_metadata, dict):
        metadata = raw_metadata
    else:
        metadata = {}
    return Document(
        uri=str(uri),
        title=str(title),
        sections=sections,
        metadata=metadata if isinstance(metadata, dict) else {},
    )


class PostgresDocumentArchive:
    """A shared Postgres archive for a worker fleet (``pg`` extra).

    Uses the ``reactifact`` PostgreSQL schema by default; pass ``schema=`` to
    override, or ``schema=None`` for legacy search_path tables.
    """

    _SCHEMA = (
        """
        CREATE TABLE IF NOT EXISTS archived_documents (
            source_id  TEXT NOT NULL,
            uri        TEXT NOT NULL,
            title      TEXT NOT NULL,
            sections   JSONB NOT NULL,
            metadata   JSONB NOT NULL DEFAULT '{}'::jsonb,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (source_id, uri)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS archived_documents_uri
            ON archived_documents(uri)
        """,
        """
        ALTER TABLE archived_documents
            ADD COLUMN IF NOT EXISTS metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        """,
    )

    def __init__(
        self,
        dsn: str,
        *,
        schema: str | None = DEFAULT_PG_SCHEMA,
    ) -> None:
        from .._extras import require_extra

        self._psycopg = require_extra("PostgresDocumentArchive", "psycopg", "pg")
        self.dsn = dsn
        self.schema = validate_pg_schema(schema)
        self._ensure_schema()

    def _connect(self) -> Any:
        return self._psycopg.connect(self.dsn)

    def _q(self, sql: str) -> str:
        return qualify_pg_sql(sql, self.schema, ("archived_documents",))

    def _ensure_schema(self) -> None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                prepare_pg_schema(
                    cursor,
                    schema=self.schema,
                    tables=("archived_documents",),
                    legacy_tables=("archived_documents",),
                )
                for statement in self._SCHEMA:
                    cursor.execute(self._q(statement))
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

    async def put(self, source_id: str, document: Document) -> None:
        await asyncio.to_thread(self._put, source_id, document)

    def _put(self, source_id: str, document: Document) -> None:
        import psycopg.types.json  # type: ignore[import-not-found]

        sections = [section.model_dump(mode="json") for section in document.sections]
        metadata = dict(document.metadata)
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(
                    self._q(
                        """
                    INSERT INTO archived_documents
                        (source_id, uri, title, sections, metadata, updated_at)
                    VALUES (%s, %s, %s, %s, %s, now())
                    ON CONFLICT(source_id, uri) DO UPDATE SET
                        title = EXCLUDED.title,
                        sections = EXCLUDED.sections,
                        metadata = EXCLUDED.metadata,
                        updated_at = now()
                        """
                    ),
                    (
                        source_id,
                        document.uri,
                        document.title,
                        psycopg.types.json.Jsonb(sections),
                        psycopg.types.json.Jsonb(metadata),
                    ),
                )
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

    async def get(self, uri: str, *, source_id: str | None = None) -> Document | None:
        return await asyncio.to_thread(self._get, uri, source_id)

    def _get(self, uri: str, source_id: str | None) -> Document | None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                if source_id is None:
                    cursor.execute(
                        self._q(
                            "SELECT uri, title, sections, metadata "
                            "FROM archived_documents "
                            "WHERE uri = %s ORDER BY source_id LIMIT 1"
                        ),
                        (uri,),
                    )
                else:
                    cursor.execute(
                        self._q(
                            "SELECT uri, title, sections, metadata "
                            "FROM archived_documents "
                            "WHERE source_id = %s AND uri = %s"
                        ),
                        (source_id, uri),
                    )
                row = cursor.fetchone()
            finally:
                cursor.close()
        finally:
            connection.close()
        return _row_to_document(row) if row is not None else None

    async def get_text(self, uri: str, *, source_id: str | None = None) -> str | None:
        """The archived document's flat text, or `None` when absent."""
        document = await self.get(uri, source_id=source_id)
        return document_text(document) if document is not None else None

    async def list_documents(self, source_id: str | None = None) -> list[Document]:
        return await asyncio.to_thread(self._list, source_id)

    def _list(self, source_id: str | None) -> list[Document]:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                if source_id is None:
                    cursor.execute(
                        self._q(
                            "SELECT uri, title, sections, metadata "
                            "FROM archived_documents ORDER BY source_id, uri"
                        )
                    )
                else:
                    cursor.execute(
                        self._q(
                            "SELECT uri, title, sections, metadata "
                            "FROM archived_documents WHERE source_id = %s ORDER BY uri"
                        ),
                        (source_id,),
                    )
                rows = cursor.fetchall()
            finally:
                cursor.close()
        finally:
            connection.close()
        return [_row_to_document(row) for row in rows]

    async def reconcile(self, source_id: str, uris: Collection[str]) -> None:
        await asyncio.to_thread(self._reconcile, source_id, set(uris))

    def _reconcile(self, source_id: str, uris: set[str]) -> None:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(
                    self._q("SELECT uri FROM archived_documents WHERE source_id = %s"),
                    (source_id,),
                )
                previous = {str(row[0]) for row in cursor.fetchall()}
                for stale in previous - uris:
                    cursor.execute(
                        self._q(
                            "DELETE FROM archived_documents WHERE source_id = %s AND uri = %s"
                        ),
                        (source_id, stale),
                    )
            finally:
                cursor.close()
            connection.commit()
        finally:
            connection.close()

    async def aclose(self) -> None:
        """No-op: connections are opened per operation."""


__all__ = [
    "DocumentArchive",
    "PostgresDocumentArchive",
    "SqliteDocumentArchive",
]
