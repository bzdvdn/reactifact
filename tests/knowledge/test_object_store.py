from __future__ import annotations

import asyncio
from types import SimpleNamespace

from reactifact.knowledge import AzureBlobConnector, GcsConnector


class _GcsBlob:
    def __init__(self, name: str, data: bytes, content_type: str, generation: int):
        self.name = name
        self.data = data
        self.content_type = content_type
        self.generation = generation
        self.etag = f"etag-{generation}"

    def download_as_bytes(self) -> bytes:
        return self.data


class _GcsBucket:
    def __init__(self, blobs: dict[str, _GcsBlob]) -> None:
        self.blobs = blobs

    def blob(self, name: str) -> _GcsBlob:
        return self.blobs[name]


class _Gcs:
    def __init__(self, blobs: dict[str, _GcsBlob]) -> None:
        self.blobs = blobs
        self.closed = False

    def list_blobs(self, bucket: str, prefix: str = ""):
        return [blob for name, blob in self.blobs.items() if name.startswith(prefix)]

    def bucket(self, name: str) -> _GcsBucket:
        return _GcsBucket(self.blobs)

    def close(self) -> None:
        self.closed = True


def test_gcs_connector_lists_and_fetches_objects() -> None:
    client = _Gcs(
        {
            "docs/guide.md": _GcsBlob("docs/guide.md", b"# Guide", "text/markdown", 7),
            "docs/binary.exe": _GcsBlob("docs/binary.exe", b"x", None, 8),
        }
    )
    connector = GcsConnector(
        "bucket", prefix="docs/", client=client, extensions=(".md",)
    )
    metas = asyncio.run(connector.list_documents())
    assert [meta.uri for meta in metas] == ["docs/guide.md"]
    assert metas[0].fingerprint == "7"

    documents = asyncio.run(connector.fetch(uris={"docs/guide.md"}))
    assert documents[0].data == b"# Guide"
    assert documents[0].metadata["sourceUrl"] == "gs://bucket/docs/guide.md"

    asyncio.run(connector.aclose())
    assert client.closed is True


class _Downloader:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def readall(self) -> bytes:
        return self.data


class _AzureBlob:
    def __init__(self, name: str, data: bytes, content_type: str, etag: str):
        self.name = name
        self.data = data
        self.etag = f'"{etag}"'
        self.content_settings = SimpleNamespace(content_type=content_type)


class _AzureContainer:
    def __init__(self, blobs: dict[str, _AzureBlob]) -> None:
        self.blobs = blobs

    def list_blobs(self, name_starts_with: str = ""):
        return [
            blob
            for name in self.blobs
            if name.startswith(name_starts_with)
            for blob in [self.blobs[name]]
        ]

    def download_blob(self, name: str) -> _Downloader:
        return _Downloader(self.blobs[name].data)


class _Azure:
    def __init__(self, blobs: dict[str, _AzureBlob]) -> None:
        self.blobs = blobs
        self.closed = False

    def get_container_client(self, container: str) -> _AzureContainer:
        return _AzureContainer(self.blobs)

    def close(self) -> None:
        self.closed = True


def test_azure_connector_lists_and_fetches_blobs() -> None:
    client = _Azure(
        {
            "docs/guide.md": _AzureBlob(
                "docs/guide.md", b"# Guide", "text/markdown", "e1"
            ),
            "docs/binary.exe": _AzureBlob("docs/binary.exe", b"x", None, "e2"),
        }
    )
    connector = AzureBlobConnector(
        "container", prefix="docs/", client=client, extensions=(".md",)
    )
    metas = asyncio.run(connector.list_documents())
    assert [meta.uri for meta in metas] == ["docs/guide.md"]
    assert metas[0].fingerprint == "e1"

    documents = asyncio.run(connector.fetch(uris={"docs/guide.md"}))
    assert documents[0].data == b"# Guide"
    assert documents[0].metadata["sourceUrl"] == "azure://container/docs/guide.md"

    asyncio.run(connector.aclose())
    assert client.closed is True
