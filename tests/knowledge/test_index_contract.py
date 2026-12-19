"""The shared `assert_index_contract` suite against every built-in backend."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from reactifact.knowledge import (
    ChromaIndex,
    MemoryIndex,
    PgVectorIndex,
    QdrantIndex,
    SqliteIndex,
    assert_index_contract,
)
from reactifact.knowledge.indexes import tokenize

# ---------------------------------------------------------------------------
# Chroma fake
# ---------------------------------------------------------------------------


def _chroma_match(metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_chroma_match(metadata, clause) for clause in where["$and"])
    return all(metadata.get(key) == value for key, value in where.items())


class ChromaCollection:
    def __init__(self) -> None:
        self.points: dict[str, dict[str, Any]] = {}

    def upsert(
        self,
        *,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for pid, embedding, document, metadata in zip(
            ids, embeddings, documents, metadatas, strict=True
        ):
            self.points[pid] = {
                "embedding": embedding,
                "document": document,
                "metadata": metadata,
            }

    def query(
        self,
        *,
        query_embeddings: list[list[float]],
        n_results: int,
        where: dict[str, Any] | None = None,
        include: list[str] | None = None,
    ) -> dict[str, Any]:
        del include
        vector = query_embeddings[0]
        items = [
            (pid, point)
            for pid, point in self.points.items()
            if _chroma_match(point["metadata"], where)
        ]
        scored = [
            (
                sum(a * b for a, b in zip(vector, point["embedding"], strict=True)),
                pid,
                point,
            )
            for pid, point in items
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        selected = scored[:n_results]
        return {
            "ids": [[pid for _, pid, _ in selected]],
            "documents": [[point["document"] for _, _, point in selected]],
            "metadatas": [[point["metadata"] for _, _, point in selected]],
            "distances": [[1.0 - score for score, _, _ in selected]],
        }

    def get(
        self,
        *,
        where: dict[str, Any] | None = None,
        include: list[str] | None = None,
    ) -> dict[str, Any]:
        del include
        items = [
            (pid, point)
            for pid, point in self.points.items()
            if _chroma_match(point["metadata"], where)
        ]
        return {
            "ids": [pid for pid, _ in items],
            "metadatas": [point["metadata"] for _, point in items],
        }

    def delete(self, *, ids: list[str]) -> None:
        for pid in ids:
            self.points.pop(pid, None)

    def count(self) -> int:
        return len(self.points)


class ChromaClient:
    def __init__(self) -> None:
        self.collections: dict[str, ChromaCollection] = {}

    def get_or_create_collection(
        self, *, name: str, metadata: dict[str, Any]
    ) -> ChromaCollection:
        del metadata
        return self.collections.setdefault(name, ChromaCollection())


# ---------------------------------------------------------------------------
# Qdrant fake
# ---------------------------------------------------------------------------


class QdrantServer:
    def __init__(self) -> None:
        self.dimensions: int | None = None
        self.points: dict[str, dict[str, Any]] = {}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _match_clause(self, payload: dict[str, Any], clause: dict[str, Any]) -> bool:
        if "should" in clause:
            return any(self._match_clause(payload, item) for item in clause["should"])
        if "is_empty" in clause:
            key = clause["is_empty"]["key"]
            value = payload.get(key)
            return value is None or value == [] or value == {}
        if "key" in clause and "match" in clause:
            key = clause["key"]
            match = clause["match"]
            value = payload.get(key)
            if "any" in match:
                return isinstance(value, list) and any(
                    candidate in value for candidate in match["any"]
                )
            if "text" in match:
                return str(match["text"]).lower() in tokenize(str(payload.get(key, "")))
            if "value" in match:
                return bool(value == match["value"])
        return False

    def _matches(self, payload: dict[str, Any], filt: dict[str, Any] | None) -> bool:
        if not filt:
            return True
        if not all(
            self._match_clause(payload, clause) for clause in filt.get("must", [])
        ):
            return False
        should = filt.get("should", [])
        return not should or any(
            self._match_clause(payload, clause) for clause in should
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body = json.loads(request.content) if request.content else {}
        if method == "GET" and path == "/collections/contract":
            if self.dimensions is None:
                return httpx.Response(404, json={})
            return httpx.Response(
                200,
                json={
                    "result": {
                        "config": {"params": {"vectors": {"size": self.dimensions}}},
                        "points_count": len(self.points),
                    }
                },
            )
        if method == "PUT" and path == "/collections/contract":
            self.dimensions = body["vectors"]["size"]
            return httpx.Response(200, json={"result": True})
        if method == "PUT" and path == "/collections/contract/points":
            for point in body.get("points", []):
                self.points[str(point["id"])] = {
                    "vector": list(point["vector"]),
                    "payload": json.loads(json.dumps(point["payload"])),
                }
            return httpx.Response(200, json={"result": True})
        if method == "POST" and path == "/collections/contract/points/search":
            vector = body["vector"]
            matches = [
                (
                    sum(a * b for a, b in zip(vector, point["vector"], strict=True)),
                    pid,
                    point,
                )
                for pid, point in self.points.items()
                if self._matches(point["payload"], body.get("filter"))
            ]
            matches.sort(key=lambda item: item[0], reverse=True)
            return httpx.Response(
                200,
                json={
                    "result": [
                        {"id": pid, "score": score, "payload": point["payload"]}
                        for score, pid, point in matches[: body.get("limit", 5)]
                    ]
                },
            )
        if method == "PUT" and path == "/collections/contract/index":
            return httpx.Response(200, json={"result": True})
        if method == "POST" and path == "/collections/contract/points/scroll":
            scroll_matches = [
                {"id": pid, "payload": point["payload"]}
                for pid, point in self.points.items()
                if self._matches(point["payload"], body.get("filter"))
            ]
            return httpx.Response(
                200,
                json={"result": {"points": scroll_matches[: body.get("limit", 100)]}},
            )
        if method == "POST" and path == "/collections/contract/points/delete":
            for pid in body.get("points", []):
                self.points.pop(str(pid), None)
            return httpx.Response(200, json={"result": True})
        return httpx.Response(404, json={"error": "unexpected path"})


# ---------------------------------------------------------------------------
# PgVector fake
# ---------------------------------------------------------------------------


class PgSQL:
    def __init__(self, text: str) -> None:
        self.text = text

    def format(self, *args: Any, **kwargs: Any) -> PgSQL:
        return PgSQL(self.text.format(*[str(arg) for arg in args], **kwargs))

    def join(self, items: list[Any]) -> PgSQL:
        return PgSQL(self.text.join(str(item) for item in items))

    def __str__(self) -> str:
        return self.text


class PgSqlModule:
    @staticmethod
    def SQL(text: str) -> PgSQL:  # noqa: N802
        return PgSQL(text)

    @staticmethod
    def Identifier(value: str) -> PgSQL:  # noqa: N802
        return PgSQL(f'"{value}"')

    @staticmethod
    def Literal(value: Any) -> PgSQL:  # noqa: N802
        return PgSQL(repr(value))


class PgCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.rows = rows or []

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.rows)


class PgState:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.closed_connections = 0

    @staticmethod
    def _filtered_rows(
        rows: dict[str, dict[str, Any]],
        *,
        filters: dict[str, Any] | None,
        source: str | None,
        principals: list[str] | None,
    ) -> list[dict[str, Any]]:
        result = []
        for row in rows.values():
            if source is not None and row["source"] != source:
                continue
            if filters is not None and not all(
                row["metadata"].get(key) == expected
                for key, expected in filters.items()
            ):
                continue
            if principals is not None:
                acl = row["metadata"].get("acl")
                if isinstance(acl, list) and acl and not (set(acl) & set(principals)):
                    continue
            result.append(row)
        return result

    @staticmethod
    def _conditions(
        text: str, params: Any, start: int, end: int
    ) -> tuple[dict[str, Any] | None, str | None, list[str] | None, int]:
        idx = start
        filters: dict[str, Any] | None = None
        source: str | None = None
        principals: list[str] | None = None
        if "metadata @>" in text:
            filters = json.loads(params[idx])
            idx += 1
        if "source = %s" in text:
            source = str(params[idx])
            idx += 1
        if "metadata ? 'acl'" in text:
            principals = list(params[idx])
            idx += 1
        assert idx == end
        return filters, source, principals, idx


class PgConnection:
    def __init__(self, db: PgState) -> None:
        self.db = db
        self.closed = False

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.db.closed_connections += 1

    async def execute(self, statement: Any, params: Any = ()) -> PgCursor:
        text = " ".join(str(statement).split())
        params = tuple(params or ())
        if "format_type" in text or text.startswith("CREATE"):
            return PgCursor()
        if "INSERT INTO" in text:
            for index in range(0, len(params), 7):
                pid, uri, chunk_text, source, artifact_hash, vector, metadata = params[
                    index : index + 7
                ]
                self.db.rows[str(pid)] = {
                    "id": str(pid),
                    "uri": uri,
                    "text": chunk_text,
                    "source": source,
                    "hash": artifact_hash,
                    "vector": json.loads(vector),
                    "metadata": json.loads(metadata),
                }
            return PgCursor()
        if "SELECT count(*)" in text:
            return PgCursor([(len(self.db.rows),)])
        if "ORDER BY embedding" in text:
            vector = json.loads(params[0])
            filters, source, principals, _ = self.db._conditions(
                text, params, 1, len(params) - 2
            )
            rows = self.db._filtered_rows(
                self.db.rows, filters=filters, source=source, principals=principals
            )
            scored = [
                (
                    sum(a * b for a, b in zip(vector, row["vector"], strict=True)),
                    row,
                )
                for row in rows
            ]
            scored.sort(key=lambda item: item[0], reverse=True)
            limit = int(params[-1])
            return PgCursor(
                [
                    (row["text"], row["uri"], row["metadata"], score)
                    for score, row in scored[:limit]
                ]
            )
        if "ts_rank" in text:
            query_tokens = set(tokenize(str(params[0])))
            filters, source, principals, _ = self.db._conditions(
                text, params, 2, len(params) - 1
            )
            rows = self.db._filtered_rows(
                self.db.rows, filters=filters, source=source, principals=principals
            )
            matched = []
            for row in rows:
                overlap = len(query_tokens & set(tokenize(row["text"])))
                if overlap:
                    matched.append((overlap, row))
            matched.sort(key=lambda item: item[0], reverse=True)
            limit = int(params[-1])
            return PgCursor(
                [
                    (row["text"], row["uri"], row["metadata"], float(score))
                    for score, row in matched[:limit]
                ]
            )
        if "DELETE FROM" in text:
            if "NOT IN" in text:
                source = str(params[0])
                uris = list(params[1])
                hashes = list(params[2])
                current = dict(zip(uris, hashes, strict=True))
                for pid, row in list(self.db.rows.items()):
                    if row["source"] == source and (
                        row["uri"] not in current or current[row["uri"]] != row["hash"]
                    ):
                        del self.db.rows[pid]
            else:
                source = str(params[0])
                for pid, row in list(self.db.rows.items()):
                    if row["source"] == source:
                        del self.db.rows[pid]
            return PgCursor()
        return PgCursor()


class PgPsycopg:
    def __init__(self, db: PgState) -> None:
        self.db = db
        self.AsyncConnection = self

    async def connect(self, dsn: str, *, autocommit: bool = False) -> PgConnection:
        del dsn, autocommit
        return PgConnection(self.db)


def _install_pg(monkeypatch: pytest.MonkeyPatch) -> PgState:
    import reactifact.knowledge.indexes.pgvector as pg_module

    db = PgState()
    psycopg = PgPsycopg(db)

    def fake_require_extra(component: str, module: str, extra: str) -> Any:
        del component, extra
        return psycopg if module == "psycopg" else PgSqlModule

    monkeypatch.setattr(pg_module, "require_extra", fake_require_extra)
    return db


# ---------------------------------------------------------------------------
# Contract tests
# ---------------------------------------------------------------------------


def test_memory_index_contract() -> None:
    asyncio.run(assert_index_contract(MemoryIndex()))


def test_sqlite_index_contract(tmp_path: Any) -> None:
    index = SqliteIndex(str(tmp_path / "contract.sqlite3"))
    asyncio.run(assert_index_contract(index))


def test_chroma_index_contract() -> None:
    index = ChromaIndex(collection="contract", client=ChromaClient())
    asyncio.run(
        assert_index_contract(index, keyword_search=False, batch=True, count=True)
    )


def test_qdrant_index_contract() -> None:
    server = QdrantServer()
    index = QdrantIndex(
        "http://qdrant.test",
        "contract",
        retries=0,
        transport=server.transport(),
    )
    asyncio.run(assert_index_contract(index))


def test_pgvector_index_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    db = _install_pg(monkeypatch)
    index = PgVectorIndex("postgresql://test", table="contract")
    asyncio.run(assert_index_contract(index))
    assert db.closed_connections >= 1


def test_contract_capability_and_close_checks() -> None:
    with pytest.raises(AssertionError, match="does not implement keyword_search"):
        asyncio.run(
            assert_index_contract(object(), keyword_search=True)  # type: ignore[arg-type]
        )
    with pytest.raises(AssertionError, match="does not implement upsert_batch"):
        asyncio.run(assert_index_contract(MemoryIndex(), batch=True))

    class NoCloseMemory(MemoryIndex):
        aclose = None  # type: ignore[assignment]

    with pytest.raises(AssertionError, match="does not implement aclose"):
        asyncio.run(assert_index_contract(NoCloseMemory()))

    # Optional capabilities can be skipped explicitly.
    asyncio.run(
        assert_index_contract(
            MemoryIndex(), keyword_search=False, count=False, close=False
        )
    )
