"""Knowledge-pipeline SourceCapture: Document metadata, archive and failures."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from reactifact.capture import (
    CaptureStatus,
    FileCaptureStore,
    capture_from_metadata,
)
from reactifact.knowledge import (
    Document,
    FilesystemConnector,
    HashEmbedder,
    KnowledgePipeline,
    MemoryIndex,
    RawDocument,
    SqliteDocumentArchive,
)


class BrokenExtractor:
    async def extract(self, document: RawDocument) -> Document:
        raise ValueError(f"cannot parse {document.uri}")


def test_knowledge_pipeline_attaches_capture_to_document_and_archive(
    tmp_path: Path,
) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    page = docs / "a.md"
    page.write_text("# A\n\nvitamin D prevents colds.\n", encoding="utf-8")
    archive = SqliteDocumentArchive(tmp_path / "archive.sqlite3")
    capture_store = FileCaptureStore(tmp_path / "captures")
    pipeline = KnowledgePipeline(
        FilesystemConnector(str(docs), source_id="docs"),
        embedder=HashEmbedder(dimensions=16),
        index=MemoryIndex(),
        archive=archive,
        capture=True,
        capture_store=capture_store,
    )
    report = asyncio.run(pipeline.run())
    assert report.documents_ingested == 1
    assert report.documents_failed == 0

    stored = asyncio.run(archive.get("a.md", source_id="docs"))
    assert stored is not None
    capture = capture_from_metadata(stored.metadata)
    assert capture is not None
    assert capture.status == CaptureStatus.OK
    assert capture.raw_sha256 == hashlib.sha256(page.read_bytes()).hexdigest()
    assert capture.raw_archived is True
    assert capture.locator == "a.md"
    assert capture.source_id == "docs"
    assert capture.extractor is not None
    assert capture.extractor.id == "AutoExtractor"
    assert capture.extractor.config_sha256
    assert asyncio.run(capture_store.get(capture.raw_sha256)) == page.read_bytes()

    hits = asyncio.run(pipeline.query("vitamin"))
    assert hits
    assert hits[0].metadata.get("capture", {}).get("raw_sha256") == capture.raw_sha256


def test_knowledge_pipeline_records_failed_capture(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("content", encoding="utf-8")
    pipeline = KnowledgePipeline(
        FilesystemConnector(str(docs), source_id="docs"),
        embedder=HashEmbedder(dimensions=8),
        extractor=BrokenExtractor(),
        capture=True,
    )
    report = asyncio.run(pipeline.run(on_error="collect"))
    assert report.documents_failed == 1
    assert report.failures
    failed = report.failures[0].capture
    assert failed is not None
    assert failed["status"] == "failed"
    assert failed["locator"] == "a.md"
    assert "cannot parse" in failed["error"]
