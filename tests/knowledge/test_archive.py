from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest
from reactifact.knowledge import (
    Document,
    HashEmbedder,
    IndexSource,
    IngestReport,
    InMemoryConnector,
    KnowledgePipeline,
    MemoryIndex,
    Section,
    SqliteDocumentArchive,
    ingest_all,
)


def _document(uri: str, body: str, **metadata: object) -> Document:
    return Document(
        uri=uri,
        title=uri,
        sections=(Section(heading="Body", body=body),),
        metadata=dict(metadata),
    )


def test_sqlite_archive_round_trips_and_reconciles(tmp_path) -> None:
    archive = SqliteDocumentArchive(tmp_path / "archive.sqlite3")
    asyncio.run(archive.put("docs", _document("a.md", "alpha", sourceUrl="a.md")))
    asyncio.run(archive.put("docs", _document("b.md", "beta")))

    stored = asyncio.run(archive.get("a.md", source_id="docs"))
    assert stored is not None
    assert stored.sections[0].body == "alpha"
    assert stored.metadata == {"sourceUrl": "a.md"}
    assert [
        document.uri for document in asyncio.run(archive.list_documents("docs"))
    ] == [
        "a.md",
        "b.md",
    ]
    assert "alpha" in (asyncio.run(archive.get_text("a.md", source_id="docs")) or "")

    asyncio.run(archive.reconcile("docs", {"a.md"}))
    assert asyncio.run(archive.get("b.md", source_id="docs")) is None
    asyncio.run(archive.aclose())


def test_sqlite_archive_migrates_a_0_38_schema_and_keeps_old_rows(tmp_path) -> None:
    path = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE archived_documents (
            source_id  TEXT NOT NULL,
            uri        TEXT NOT NULL,
            title      TEXT NOT NULL,
            sections   TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (source_id, uri)
        )
        """
    )
    connection.execute(
        "INSERT INTO archived_documents VALUES (?, ?, ?, ?, ?)",
        ("docs", "old.md", "old", "[]", "2026-01-01T00:00:00+00:00"),
    )
    connection.commit()
    connection.close()

    archive = SqliteDocumentArchive(path)
    old = asyncio.run(archive.get("old.md", source_id="docs"))
    assert old is not None
    assert old.metadata == {}

    asyncio.run(archive.put("docs", _document("new.md", "new", sourceUrl="new.md")))
    stored = asyncio.run(archive.get("new.md", source_id="docs"))
    assert stored is not None
    assert stored.metadata == {"sourceUrl": "new.md"}
    asyncio.run(archive.aclose())


def test_pipeline_archive_powers_a_query_only_index_source(tmp_path) -> None:
    archive = SqliteDocumentArchive(tmp_path / "archive.sqlite3")
    index = MemoryIndex()
    pipeline = KnowledgePipeline(
        InMemoryConnector(
            {"guide.md": "# Guide\n\nRefunds are available within 30 days."}
        ),
        embedder=HashEmbedder(dimensions=16),
        index=index,
        archive=archive,
    )
    try:
        report = asyncio.run(pipeline.run())
        assert report.documents_ingested == 1

        source = IndexSource.from_index(
            index,
            pipeline.embedder,
            archive=archive,
            expand="document",
        )
        refs = asyncio.run(source.asearch("refund", limit=3))
        assert refs
        assert refs[0].metadata["sourceUrl"] == "guide.md"
        text = asyncio.run(source.resolve(refs[0]))
        assert "Refunds are available within 30 days." in text
        document = asyncio.run(source.resolve_document(refs[0]))
        assert document.metadata["sourceUrl"] == "guide.md"
    finally:
        asyncio.run(pipeline.aclose())


class _ClosingPipeline:
    source_id = "fake"

    def __init__(self) -> None:
        self.closed = False

    async def run(self, **kwargs) -> IngestReport:
        del kwargs
        return IngestReport(1, 1, source_id=self.source_id)

    async def aclose(self) -> None:
        self.closed = True


def test_ingest_all_can_close_owned_pipelines() -> None:
    kept = _ClosingPipeline()
    asyncio.run(ingest_all([kept]))
    assert kept.closed is False

    owned = _ClosingPipeline()
    reports = asyncio.run(ingest_all([owned], close=True))
    assert reports[0].chunks_indexed == 1
    assert owned.closed is True


@pytest.mark.skipif(not os.environ.get("TEST_PG_DSN"), reason="TEST_PG_DSN not set")
def test_postgres_archive_roundtrips_and_reconciles() -> None:
    import uuid

    pytest.importorskip("psycopg")
    from reactifact.knowledge import PostgresDocumentArchive

    source_id = f"pg-docs-{uuid.uuid4().hex[:8]}"
    archive = PostgresDocumentArchive(os.environ["TEST_PG_DSN"])

    async def scenario() -> None:
        try:
            await archive.put(source_id, _document("a.md", "alpha", sourceUrl="a.md"))
            await archive.put(source_id, _document("b.md", "beta"))

            stored = await archive.get("a.md", source_id=source_id)
            assert stored is not None
            assert stored.sections[0].body == "alpha"
            assert stored.metadata == {"sourceUrl": "a.md"}
            assert "alpha" in (
                await archive.get_text("a.md", source_id=source_id) or ""
            )
            assert [
                document.uri for document in await archive.list_documents(source_id)
            ] == ["a.md", "b.md"]

            await archive.reconcile(source_id, {"a.md"})
            assert await archive.get("b.md", source_id=source_id) is None
        finally:
            await archive.reconcile(source_id, set())
            await archive.aclose()

    asyncio.run(scenario())
