"""SQLite index — a persistent, zero-infrastructure vector store."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

from ..errors import ConfigError
from ..models import Chunk, SearchHit
from .acl import acl_visible
from .base import check_dimensions, chunk_point_id
from .keyword import bm25_scores, tokenize
from .math import clamp, cosine_similarity

_SCHEMA = """
CREATE TABLE IF NOT EXISTS points (
    id            TEXT PRIMARY KEY,
    source_id     TEXT NOT NULL,
    artifact_hash TEXT NOT NULL,
    uri           TEXT NOT NULL,
    text          TEXT NOT NULL,
    metadata      TEXT NOT NULL,
    vector        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_points_source ON points(source_id);
"""


class SqliteIndex:
    """Persistent index backed by one SQLite file (or `:memory:`)."""

    def __init__(self, path: str, *, dimensions: int | None = None) -> None:
        if dimensions is not None and dimensions < 1:
            raise ValueError("dimensions must be >= 1")
        self.path = path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None
        self._dimensions: int | None = dimensions

    def _connect(self) -> sqlite3.Connection:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, check_same_thread=False)
        connection.executescript(_SCHEMA)
        return connection

    def _get_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = self._connect()
        return self._connection

    def _check_dimensions_locked(
        self,
        connection: sqlite3.Connection,
        vector: list[float],
    ) -> None:
        size = check_dimensions(self._dimensions, vector, backend="sqlite")
        if self._dimensions is None:
            row = connection.execute("SELECT vector FROM points LIMIT 1").fetchone()
            if row is not None:
                stored = len(json.loads(row[0]))
                if stored != size:
                    raise ConfigError(
                        f"sqlite index is {stored}-dimensional, but expected {size}"
                    )
            self._dimensions = size

    async def upsert(
        self,
        chunk: Chunk,
        vector: list[float],
        *,
        source_id: str,
        artifact_hash: str,
    ) -> None:
        """Insert or replace one point in the SQLite table."""
        pid = str(chunk_point_id(chunk))

        def _write() -> None:
            connection = self._get_connection()
            with self._lock:
                self._check_dimensions_locked(connection, vector)
                connection.execute(
                    """
                    INSERT INTO points
                        (id, source_id, artifact_hash, uri, text, metadata, vector)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        source_id = excluded.source_id,
                        artifact_hash = excluded.artifact_hash,
                        uri = excluded.uri,
                        text = excluded.text,
                        metadata = excluded.metadata,
                        vector = excluded.vector
                    """,
                    (
                        pid,
                        source_id,
                        artifact_hash,
                        chunk.source_uri,
                        chunk.text,
                        json.dumps(chunk.metadata, ensure_ascii=False),
                        json.dumps(vector),
                    ),
                )
                connection.commit()

        await asyncio.to_thread(_write)

    async def reconcile(
        self,
        source_id: str,
        current: Mapping[str, str],
    ) -> None:
        """Delete points for this source that are no longer current."""

        def _run() -> None:
            connection = self._get_connection()
            with self._lock:
                rows = connection.execute(
                    "SELECT id, uri, artifact_hash FROM points WHERE source_id = ?",
                    (source_id,),
                ).fetchall()
                stale = [
                    row[0]
                    for row in rows
                    if row[1] not in current or current[row[1]] != row[2]
                ]
                if stale:
                    connection.executemany(
                        "DELETE FROM points WHERE id = ?",
                        [(pid,) for pid in stale],
                    )
                    connection.commit()

        await asyncio.to_thread(_run)

    async def search(
        self,
        vector: list[float],
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        """Rank points by cosine similarity to `vector`."""

        def _read() -> list[tuple[float, str, str, dict[str, object]]]:
            connection = self._get_connection()
            with self._lock:
                self._check_dimensions_locked(connection, vector)
                query = "SELECT text, uri, metadata, vector FROM points"
                params: tuple[object, ...] = ()
                if source_id is not None:
                    query += " WHERE source_id = ?"
                    params = (source_id,)
                rows = connection.execute(query, params).fetchall()
            scored: list[tuple[float, str, str, dict[str, object]]] = []
            for text, uri, metadata_raw, vector_raw in rows:
                metadata = json.loads(metadata_raw)
                if filters and not all(
                    str(metadata.get(key)) == value for key, value in filters.items()
                ):
                    continue
                if not acl_visible(metadata, principals):
                    continue
                stored = json.loads(vector_raw)
                scored.append(
                    (
                        clamp(cosine_similarity(vector, stored)),
                        text,
                        uri,
                        metadata,
                    )
                )
            scored.sort(key=lambda item: item[0], reverse=True)
            return scored

        scored = await asyncio.to_thread(_read)
        return [
            SearchHit(
                text=text,
                source_uri=uri,
                metadata=metadata,
                score=score,
            )
            for score, text, uri, metadata in scored[:top_k]
        ]

    async def keyword_search(
        self,
        text: str,
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        """Rank points by BM25 keyword score for `text`."""

        def _read() -> list[tuple[str, str, dict[str, object]]]:
            connection = self._get_connection()
            with self._lock:
                query = "SELECT text, uri, metadata FROM points"
                params: tuple[object, ...] = ()
                if source_id is not None:
                    query += " WHERE source_id = ?"
                    params = (source_id,)
                rows = connection.execute(query, params).fetchall()
            kept: list[tuple[str, str, dict[str, object]]] = []
            for row_text, uri, metadata_raw in rows:
                metadata = json.loads(metadata_raw)
                if filters and not all(
                    str(metadata.get(key)) == value for key, value in filters.items()
                ):
                    continue
                if not acl_visible(metadata, principals):
                    continue
                kept.append((row_text, uri, metadata))
            return kept

        rows = await asyncio.to_thread(_read)
        query_tokens = tokenize(text)
        if not query_tokens:
            return []
        scores = bm25_scores(query_tokens, [tokenize(row[0]) for row in rows])
        ranked = sorted(
            (
                (row, score)
                for row, score in zip(rows, scores, strict=True)
                if score > 0.0
            ),
            key=lambda item: item[1],
            reverse=True,
        )
        return [
            SearchHit(
                text=row_text,
                source_uri=uri,
                metadata=metadata,
                score=score,
            )
            for (row_text, uri, metadata), score in ranked[:top_k]
        ]

    async def count(self) -> int:
        """Number of stored points."""

        def _count() -> int:
            connection = self._get_connection()
            with self._lock:
                row = connection.execute("SELECT COUNT(*) FROM points").fetchone()
            return int(row[0]) if row else 0

        return await asyncio.to_thread(_count)

    async def aclose(self) -> None:
        """Close the persistent SQLite connection (idempotent)."""

        def _close() -> None:
            with self._lock:
                if self._connection is not None:
                    self._connection.close()
                    self._connection = None

        await asyncio.to_thread(_close)


__all__ = ["SqliteIndex"]
