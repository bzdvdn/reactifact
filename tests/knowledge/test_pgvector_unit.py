"""PgVectorIndex SQL/control-flow contract against a fake psycopg driver."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from reactifact.knowledge import Chunk, ConfigError, PgVectorIndex


class FakeSQL:
    def __init__(self, text: str) -> None:
        self.text = text
        self.parts: tuple[Any, ...] = ()

    def format(self, *args: Any, **kwargs: Any) -> FakeSQL:
        rendered = self.text.format(*[str(arg) for arg in args], **kwargs)
        result = FakeSQL(rendered)
        result.parts = args
        return result

    def join(self, items: list[Any]) -> FakeSQL:
        return FakeSQL(self.text.join(str(item) for item in items))

    def __str__(self) -> str:
        return self.text


class FakeSqlModule:
    @staticmethod
    def SQL(text: str) -> FakeSQL:  # noqa: N802 — mirrors psycopg.sql
        return FakeSQL(text)

    @staticmethod
    def Identifier(value: str) -> FakeSQL:  # noqa: N802
        return FakeSQL(f'"{value}"')

    @staticmethod
    def Literal(value: Any) -> FakeSQL:  # noqa: N802
        return FakeSQL(repr(value))


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self.rows = rows or []

    async def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    async def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.rows)


class FakeConnection:
    def __init__(self, db: FakeDB) -> None:
        self.db = db
        self.closed = False

    async def close(self) -> None:
        self.closed = True

    async def execute(self, statement: Any, params: Any = ()) -> FakeCursor:
        text = str(statement)
        self.db.statements.append((text, params))
        if "format_type" in text:
            if self.db.table_dimension is None:
                return FakeCursor()
            return FakeCursor([(f"vector({self.db.table_dimension})",)])
        if "SELECT count(*)" in text:
            return FakeCursor(self.db.count_rows)
        if "ORDER BY embedding" in text:
            return FakeCursor(self.db.search_rows)
        if "ts_rank" in text:
            return FakeCursor(self.db.keyword_rows)
        return FakeCursor()


class FakeDB:
    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.connect_count = 0
        self.closed = False
        self.table_dimension: int | None = None
        self.count_rows: list[tuple[Any, ...]] = [(3,)]
        self.search_rows: list[tuple[Any, ...]] = [
            ("refund policy", "a.md", {"documentId": "a"}, 0.9)
        ]
        self.keyword_rows: list[tuple[Any, ...]] = [
            ("refund policy", "a.md", {"documentId": "a"}, 0.8)
        ]

    def connect(self, dsn: str, *, autocommit: bool = False) -> FakeConnection:
        del dsn, autocommit
        self.connect_count += 1
        return FakeConnection(self)


class FakePsycopg:
    def __init__(self) -> None:
        self.db = FakeDB()
        self.AsyncConnection = self

    async def connect(self, dsn: str, *, autocommit: bool = False) -> FakeConnection:
        return self.db.connect(dsn, autocommit=autocommit)


def _install(monkeypatch: pytest.MonkeyPatch) -> FakeDB:
    import reactifact.knowledge.indexes.pgvector as pg_module

    db = FakeDB()
    psycopg = FakePsycopg()
    psycopg.db = db

    def fake_require_extra(component: str, module: str, extra: str) -> Any:
        del component, extra
        return psycopg if module == "psycopg" else FakeSqlModule

    monkeypatch.setattr(pg_module, "require_extra", fake_require_extra)
    return db


def test_pgvector_constructor_validation_and_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="either dsn or dsn_env"):
        PgVectorIndex(dsn="postgresql://x", dsn_env="X")
    with pytest.raises(ValueError, match="requires a 'dsn'"):
        PgVectorIndex()
    monkeypatch.delenv("PGVECTOR_TEST_DSN", raising=False)
    with pytest.raises(ValueError, match="is not set"):
        PgVectorIndex(dsn_env="PGVECTOR_TEST_DSN")
    monkeypatch.setenv("PGVECTOR_TEST_DSN", "postgresql://env")
    _install(monkeypatch)
    index = PgVectorIndex(dsn_env="PGVECTOR_TEST_DSN", table="docs", dimensions=4)
    assert index.signature.startswith("pgvector:reactifact.docs:")
    assert len(index.signature.rsplit(":", 1)[1]) == 12
    # No SQL yet; dimensions are pinned.
    asyncio.run(index.aclose())


def test_pgvector_upsert_search_keyword_count_reconcile_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _install(monkeypatch)
    index = PgVectorIndex("postgresql://test", table="docs")

    # Pre-dimension operations are no-ops for reconcile/count/search/keyword.
    assert asyncio.run(index.reconcile("s", {"a": "h"})) is None
    assert asyncio.run(index.count()) == 0
    assert asyncio.run(index.search([1.0, 0.0])) == []
    assert asyncio.run(index.keyword_search("refund")) == []
    assert db.statements
    assert all("format_type" in text for text, _ in db.statements)
    db.statements.clear()

    asyncio.run(
        index.upsert(
            Chunk(
                text="refund policy",
                source_uri="a.md",
                metadata={"documentId": "a", "tag": "finance"},
            ),
            [1.0, 0.0],
            source_id="docs",
            artifact_hash="h1",
        )
    )
    texts = [text for text, _ in db.statements]
    assert any("CREATE EXTENSION IF NOT EXISTS vector" in text for text in texts)
    assert any("CREATE TABLE IF NOT EXISTS" in text for text in texts)
    assert any('"reactifact"."docs"' in text for text in texts)
    assert any("USING GIN" in text for text in texts)
    insert_statements = [
        params for text, params in db.statements if "INSERT INTO" in text
    ]
    assert len(insert_statements) == 1
    params = insert_statements[0]
    assert params[1] == "a.md" and params[4] == "h1"
    assert json.loads(params[6]) == {"documentId": "a", "tag": "finance"}

    # Empty batches are no-ops; >500 items split into batches.
    before = len(db.statements)
    asyncio.run(index.upsert_batch([], source_id="docs"))
    assert len(db.statements) == before
    bulk = [
        (Chunk(text=f"t{i}", source_uri=f"{i}.md"), [1.0, 0.0], f"h{i}")
        for i in range(501)
    ]
    asyncio.run(index.upsert_batch(bulk, source_id="docs"))
    inserts = sum("INSERT INTO" in text for text, _ in db.statements[before:])
    assert inserts == 2

    hits = asyncio.run(
        index.search(
            [1.0, 0.0],
            top_k=2,
            filters={"tag": "finance"},
            principals=["alice"],
            source_id="docs",
        )
    )
    assert len(hits) == 1
    assert hits[0].text == "refund policy"
    assert hits[0].metadata == {"documentId": "a"}
    assert hits[0].score == 0.9
    search_stmt = db.statements[-1][0]
    assert "metadata @>" in search_stmt and "metadata ? 'acl'" in search_stmt
    assert "source = %s" in search_stmt

    no_filter_hits = asyncio.run(index.search([1.0, 0.0]))
    assert len(no_filter_hits) == 1
    assert "WHERE" not in db.statements[-1][0]

    keyword_hits = asyncio.run(
        index.keyword_search(
            "refund",
            top_k=2,
            filters={"tag": "finance"},
            principals=["alice"],
            source_id="docs",
        )
    )
    assert len(keyword_hits) == 1 and keyword_hits[0].score == 0.8
    assert "ts_rank" in db.statements[-1][0]
    assert len(asyncio.run(index.keyword_search("refund"))) == 1

    assert asyncio.run(index.count()) == 3
    asyncio.run(index.reconcile("docs", {"a.md": "h1"}))
    reconcile_stmt = db.statements[-1][0]
    assert "DELETE FROM" in reconcile_stmt and "NOT IN" in reconcile_stmt
    asyncio.run(index.reconcile("docs", {}))
    delete_all_stmt, delete_params = db.statements[-1]
    assert "DELETE FROM" in delete_all_stmt and "NOT IN" not in delete_all_stmt
    assert delete_params == ("docs",)

    # Closing is safe/idempotent and a closed connection reconnects on demand.
    connection = index._connection
    assert connection is not None
    asyncio.run(index.aclose())
    assert connection.closed is True
    asyncio.run(index.aclose())
    assert asyncio.run(index.count()) == 3
    assert db.connect_count == 2


def test_pgvector_dimension_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch)
    index = PgVectorIndex("postgresql://test", dimensions=2)
    with pytest.raises(ConfigError, match="2-dimensional"):
        asyncio.run(
            index.upsert_batch(
                [(Chunk(text="x", source_uri="x"), [1.0, 0.0, 0.0], "h")], source_id="s"
            )
        )
    with pytest.raises(ConfigError, match="pgvector index is 2-dimensional"):
        asyncio.run(index.search([1.0, 0.0, 0.0]))


def test_pgvector_infers_existing_table_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _install(monkeypatch)
    db.table_dimension = 2
    index = PgVectorIndex("postgresql://test")
    assert asyncio.run(index.count()) == 3
    assert len(asyncio.run(index.search([1.0, 0.0]))) == 1
    assert len(asyncio.run(index.keyword_search("refund"))) == 1
    asyncio.run(index.reconcile("docs", {"a.md": "h1"}))
    assert index._dimensions == 2

    # A fresh object against a mismatched existing table fails before inserting.
    mismatch = _install(monkeypatch)
    mismatch.table_dimension = 4
    fresh = PgVectorIndex("postgresql://test")
    with pytest.raises(ConfigError, match="4-dimensional"):
        asyncio.run(
            fresh.upsert(
                Chunk(text="x", source_uri="x"),
                [1.0, 0.0],
                source_id="s",
                artifact_hash="h",
            )
        )
    assert not any("INSERT INTO" in text for text, _ in mismatch.statements)
