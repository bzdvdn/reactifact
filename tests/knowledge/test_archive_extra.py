"""Archive row decoding and Postgres archive behavior via a fake driver."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import types
from typing import Any

import pytest
from reactifact.knowledge import Document, Section, SqliteDocumentArchive
from reactifact.knowledge.archive import PostgresDocumentArchive, _row_to_document


def _doc(uri: str, body: str, **metadata: object) -> Document:
    return Document(
        uri=uri,
        title=uri,
        sections=(Section(heading="H", body=body),),
        metadata=dict(metadata),
    )


def test_archive_default_path_and_row_decoding() -> None:
    assert str(SqliteDocumentArchive.default_path()).endswith(
        "knowledge/documents.sqlite3"
    )
    row = (
        "u",
        "title",
        json.dumps([{"heading": "H", "body": "B"}, "ignore"]),
        json.dumps({"tag": "x"}),
    )
    document = _row_to_document(list(row))
    assert document.sections == (Section(heading="H", body="B"),)
    assert document.metadata == {"tag": "x"}

    malformed = _row_to_document(["u", "t", "{not json", "{bad"])
    assert malformed.sections == () and malformed.metadata == {}
    listed = _row_to_document(["u", "t", [{"heading": "H", "body": "B"}], {"a": 1}])
    assert listed.metadata == {"a": 1}
    assert _row_to_document(["u", "t", 123, 456]).metadata == {}
    assert _row_to_document(["u", "t", "[]"]).metadata == {}


class FakeCursor:
    def __init__(self, db: FakePG) -> None:
        self.db = db
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        raw = " ".join(sql.split())
        self.db.raw_statements.append((raw, params))
        text = " ".join(
            re.sub(
                r'"[A-Za-z_][A-Za-z0-9_]*"\."archived_documents"',
                "archived_documents",
                sql,
            ).split()
        )
        self.db.statements.append((text, params))
        if text.startswith("INSERT INTO archived_documents"):
            source_id, uri, title, sections, metadata = params
            self.db.rows[(source_id, uri)] = (
                uri,
                title,
                sections.value,
                metadata.value,
            )
            self._rows = []
        elif text.startswith("SELECT uri FROM archived_documents"):
            source_id = params[0]
            self._rows = [
                (uri,) for (source, uri) in self.db.rows if source == source_id
            ]
        elif text.startswith("SELECT uri, title, sections, metadata"):
            if "WHERE source_id = %s AND uri = %s" in text:
                key = (params[0], params[1])
                row = self.db.rows.get(key)
                self._rows = [row] if row is not None else []
            elif "WHERE source_id = %s" in text:
                source_id = params[0]
                self._rows = sorted(
                    row
                    for (source, _uri), row in self.db.rows.items()
                    if source == source_id
                )
            elif "WHERE uri = %s" in text:
                uri = params[0]
                self._rows = [
                    row
                    for (source, _uri), row in sorted(self.db.rows.items())
                    if _uri == uri
                ][:1]
            else:
                self._rows = [row for _, row in sorted(self.db.rows.items())]
        elif text.startswith("DELETE FROM archived_documents"):
            self.db.rows.pop((params[0], params[1]), None)
            self._rows = []
        else:
            self._rows = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, db: FakePG) -> None:
        self.db = db
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.db)

    def commit(self) -> None:
        self.db.commits += 1

    def close(self) -> None:
        self.closed = True


class FakePG:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[Any, ...]] = {}
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.raw_statements: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0

    def connect(self, dsn: str) -> FakeConnection:
        del dsn
        return FakeConnection(self)


def test_postgres_archive_fake_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    del tmp_path
    db = FakePG()
    pg = types.ModuleType("psycopg")

    class Jsonb:
        def __init__(self, value: Any) -> None:
            self.value = value

    json_mod = types.ModuleType("psycopg.types.json")
    json_mod.Jsonb = Jsonb  # type: ignore[attr-defined]
    types_mod = types.ModuleType("psycopg.types")
    types_mod.json = json_mod  # type: ignore[attr-defined]
    pg.connect = db.connect  # type: ignore[attr-defined]
    pg.types = types_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", pg)
    monkeypatch.setitem(sys.modules, "psycopg.types", types_mod)
    monkeypatch.setitem(sys.modules, "psycopg.types.json", json_mod)
    import reactifact._extras as extras

    monkeypatch.setattr(extras, "require_extra", lambda *args: pg)

    archive = PostgresDocumentArchive("postgresql://test")
    assert any("CREATE TABLE" in stmt for stmt, _ in db.statements)
    raw = [stmt for stmt, _ in db.raw_statements]
    assert any('CREATE SCHEMA IF NOT EXISTS "reactifact"' in stmt for stmt in raw)
    assert any('"reactifact"."archived_documents"' in stmt for stmt in raw)

    asyncio.run(archive.put("docs", _doc("a.md", "alpha", tag="one")))
    asyncio.run(archive.put("docs", _doc("b.md", "beta")))
    asyncio.run(archive.put("other", _doc("a.md", "other source")))

    assert db.rows[("docs", "a.md")][2] == [{"heading": "H", "body": "alpha"}]
    assert db.rows[("docs", "a.md")][3] == {"tag": "one"}

    by_source = asyncio.run(archive.get("a.md", source_id="docs"))
    assert by_source is not None and by_source.metadata == {"tag": "one"}
    any_source = asyncio.run(archive.get("a.md"))
    assert any_source is not None
    assert asyncio.run(archive.get("missing.md")) is None
    assert asyncio.run(archive.get_text("a.md", source_id="docs")) == "# H\n\nalpha"
    assert asyncio.run(archive.get_text("missing.md")) is None

    docs = asyncio.run(archive.list_documents("docs"))
    assert [doc.uri for doc in docs] == ["a.md", "b.md"]
    all_docs = asyncio.run(archive.list_documents())
    assert [doc.uri for doc in all_docs] == ["a.md", "b.md", "a.md"]

    asyncio.run(archive.reconcile("docs", {"a.md"}))
    assert ("docs", "b.md") not in db.rows
    assert ("docs", "a.md") in db.rows
    asyncio.run(archive.aclose())
