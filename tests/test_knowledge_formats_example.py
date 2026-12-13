"""The mixed-format knowledge example: formats, incremental state, CLI, web, stores."""

from __future__ import annotations

import asyncio
import hashlib
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("openpyxl")
pytest.importorskip("pptx")
pytest.importorskip("defusedxml")

from examples.knowledge_formats.connector import (  # noqa: E402
    LocalCorpusConnector,
    content_type_for,
)
from examples.knowledge_formats.corpus import FILES, ensure_corpus  # noqa: E402
from examples.knowledge_formats.pipeline import (  # noqa: E402
    build_pipeline,
    corpus_dir,
    index_path,
    jobs_path,
    state_path,
)
from examples.knowledge_formats.web import create_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from reactifact.cli.knowledge import cmd_jobs, cmd_sync  # noqa: E402
from reactifact.knowledge import (  # noqa: E402
    AutoExtractor,
    AzureBlobConnector,
    GcsConnector,
    IngestStatus,
    MemoryIndex,
    SqliteDocStore,
)


@pytest.fixture(autouse=True)
def _isolated_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("KNOWLEDGE_FORMATS_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("KNOWLEDGE_FORMATS_ROOT", raising=False)
    monkeypatch.delenv("KNOWLEDGE_FORMATS_STORE", raising=False)
    yield


def _run_pipeline(connector=None, index=None, store=None):
    async def _run():
        pipeline = build_pipeline(connector, index=index)
        store_obj = store
        try:
            report = await pipeline.run(
                incremental=store_obj is not None, docstore=store_obj
            )
            hits = await pipeline.query(
                "manager approval above $100", top_k=20, hybrid=True
            )
            return report, hits
        finally:
            await pipeline.aclose()

    return asyncio.run(_run())


def test_every_format_is_extracted_and_searchable() -> None:
    root = ensure_corpus(corpus_dir())
    assert {path.name for path in root.iterdir()} == set(FILES)

    async def _sections() -> dict[str, str]:
        extractor = AutoExtractor()
        documents = await LocalCorpusConnector(root).fetch()
        return {
            document.uri: "\n".join(
                f"{section.heading}\n{section.body}" for section in document.sections
            )
            for document in [
                await extractor.extract(document) for document in documents
            ]
        }

    sections = asyncio.run(_sections())
    assert set(sections) == set(FILES)
    assert "manager approval" in sections["orders.xlsx"]
    assert "above $100" in sections["orders.xlsx"]
    assert "Refund policy" in sections["deck.pptx"]
    assert "Route pending refunds" in sections["deck.pptx"]
    assert "Starter" in sections["catalog.xml"]
    assert "30 days of delivery" in sections["handbook.md"]

    report, hits = _run_pipeline(index=MemoryIndex())
    assert report.status is IngestStatus.OK
    assert report.documents_ingested == len(FILES)
    assert report.documents_failed == 0
    assert report.chunks_indexed > 0

    uris = {hit.source_uri for hit in hits}
    assert {"handbook.md", "orders.xlsx", "deck.pptx"} <= uris


def test_incremental_run_skips_unchanged_documents() -> None:
    store = SqliteDocStore(Path(str(state_path())))
    first, _ = _run_pipeline(store=store)
    second, _ = _run_pipeline(store=store)

    assert first.documents_changed == len(FILES)
    assert first.documents_skipped == 0
    assert second.documents_changed == 0
    assert second.documents_skipped == len(FILES)


def test_cli_sync_and_jobs_share_the_ledger(capsys) -> None:
    args = Namespace(
        registry="examples.knowledge_formats.pipeline:REGISTRY",
        source=["corpus"],
        incremental=True,
        full=False,
        state=str(state_path()),
        jobs_db=str(jobs_path()),
        dsn=None,
        no_ledger=False,
        worker="test",
        json=True,
        cron=None,
        tz=None,
    )
    assert cmd_sync(args) == 0
    assert '"source_id": "corpus"' in capsys.readouterr().out
    assert index_path().exists()

    jobs = Namespace(
        source=None,
        status=None,
        limit=10,
        jobs_db=str(jobs_path()),
        dsn=None,
        json=False,
    )
    assert cmd_jobs(jobs) == 0
    output = capsys.readouterr().out
    assert "corpus" in output
    assert "ok" in output


def test_web_page_and_query_endpoint_use_the_same_files() -> None:
    with TestClient(create_app(ingest=True)) as client:
        page = client.get("/knowledge/")
        assert page.status_code == 200
        assert "knowledge" in page.text.lower()

        jobs = client.get("/knowledge/api/knowledge/jobs").json()
        assert jobs and jobs[0]["source_id"] == "corpus"
        assert jobs[0]["status"] == "ok"
        assert jobs[0]["stats"]["chunks_indexed"] > 0

        response = client.get(
            "/api/query",
            params={"q": "Starter price", "top_k": 5, "hybrid": False},
        )
        assert response.status_code == 200
        hits = response.json()["hits"]
        assert hits
        assert "catalog.xml" in {hit["uri"] for hit in hits}


class _GcsBlob:
    def __init__(self, name: str, data: bytes) -> None:
        self.name = name
        self._data = data
        self.content_type = content_type_for(name)
        self.generation = hashlib.sha256(data).hexdigest()

    def download_as_bytes(self) -> bytes:
        return self._data


class _GcsBucket:
    def __init__(self, blobs: dict[str, _GcsBlob]) -> None:
        self._blobs = blobs

    def blob(self, key: str) -> _GcsBlob:
        return self._blobs[key]


class _GcsClient:
    def __init__(self, files: dict[str, bytes]) -> None:
        self._blobs = {name: _GcsBlob(name, data) for name, data in files.items()}
        self.closed = False

    def list_blobs(self, bucket: str, prefix: str = "") -> list[_GcsBlob]:
        del bucket
        return [
            blob
            for name, blob in sorted(self._blobs.items())
            if name.startswith(prefix)
        ]

    def bucket(self, bucket: str) -> _GcsBucket:
        del bucket
        return _GcsBucket(self._blobs)

    def close(self) -> None:
        self.closed = True


class _AzureContentSettings:
    def __init__(self, content_type: str) -> None:
        self.content_type = content_type


class _AzureBlob:
    def __init__(self, name: str, data: bytes) -> None:
        self.name = name
        self._data = data
        self.etag = f'"{hashlib.sha256(data).hexdigest()}"'
        self.content_settings = _AzureContentSettings(content_type_for(name))


class _AzureDownloader:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def readall(self) -> bytes:
        return self._data


class _AzureContainer:
    def __init__(self, blobs: dict[str, _AzureBlob]) -> None:
        self._blobs = blobs

    def list_blobs(self, name_starts_with: str = "") -> list[_AzureBlob]:
        return [
            blob
            for name, blob in sorted(self._blobs.items())
            if name.startswith(name_starts_with)
        ]

    def download_blob(self, name: str) -> _AzureDownloader:
        return _AzureDownloader(self._blobs[name]._data)


class _AzureClient:
    def __init__(self, files: dict[str, bytes]) -> None:
        self._container = _AzureContainer(
            {name: _AzureBlob(name, data) for name, data in files.items()}
        )
        self.closed = False

    def get_container_client(self, container: str) -> _AzureContainer:
        del container
        return self._container

    def close(self) -> None:
        self.closed = True


def test_module_entrypoint_runs_the_demo(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KNOWLEDGE_FORMATS_DIR", str(tmp_path))
    from examples.knowledge_formats.main import main

    assert main(["--query", "Starter price", "--top-k", "2"]) == 0
    output = capsys.readouterr().out
    assert "docs=5" in output
    assert "catalog.xml" in output
    assert "next: python -m examples.knowledge_formats serve" in output


@pytest.mark.parametrize("kind", ["gcs", "azure"])
def test_object_store_connectors_ingest_the_same_bytes(kind: str) -> None:
    root = ensure_corpus(corpus_dir())
    files = {path.name: path.read_bytes() for path in root.iterdir()}
    client = _GcsClient(files) if kind == "gcs" else _AzureClient(files)
    connector = (
        GcsConnector("demo", client=client)
        if kind == "gcs"
        else AzureBlobConnector("demo", client=client)
    )

    listing = asyncio.run(connector.list_documents())
    assert {meta.uri for meta in listing} == set(FILES)
    fetched = asyncio.run(connector.fetch(uris={"deck.pptx"}))
    assert fetched[0].content_type == content_type_for("deck.pptx")
    assert fetched[0].data == files["deck.pptx"]

    report, _ = _run_pipeline(connector=connector)
    assert report.documents_ingested == len(FILES)
    assert report.documents_failed == 0
    asyncio.run(connector.aclose())
    assert client.closed is True
