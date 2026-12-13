"""Pipelines, paths and the CLI registry for the mixed-format example.

Everything is configured from the environment so the same module works for the
demo, the framework CLI and the FastAPI page:

- ``KNOWLEDGE_FORMATS_DIR``   — state, index and jobs (default ``.reactifact/knowledge_formats``)
- ``KNOWLEDGE_FORMATS_ROOT``  — local corpus directory
- ``KNOWLEDGE_FORMATS_STORE`` — ``filesystem`` (default), ``gcs`` or ``azure``
- ``KNOWLEDGE_FORMATS_BUCKET`` / ``KNOWLEDGE_FORMATS_PREFIX`` — GCS
- ``KNOWLEDGE_FORMATS_CONTAINER`` / ``KNOWLEDGE_FORMATS_PREFIX`` — Azure
- ``KNOWLEDGE_FORMATS_AZURE_CONNECTION`` or ``..._AZURE_ACCOUNT_URL``

The GCS and Azure branches construct the real framework connectors; the
optional extras and provider credentials are the only difference from the
local run.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path

from reactifact.knowledge import (
    AzureBlobConnector,
    ConfigError,
    Connector,
    DictRegistry,
    Embedder,
    GcsConnector,
    HashEmbedder,
    Indexer,
    IngestReport,
    IngestSpec,
    KnowledgePipeline,
    OffloadMode,
    OffloadPolicy,
    SectionsChunker,
    SqliteIndex,
    SqliteJobLedger,
    run_specs_sync,
)

from .connector import SUPPORTED_EXTENSIONS, LocalCorpusConnector
from .corpus import ensure_corpus

SOURCE_ID = "corpus"
CHUNK_MAX_TOKENS = 300
CHUNK_OVERLAP = 40
EMBEDDING_DIMENSIONS = 128


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else None


def base_dir() -> Path:
    """Directory for the index, docstore state and job ledger."""
    return Path(_env("KNOWLEDGE_FORMATS_DIR") or ".reactifact/knowledge_formats")


def corpus_dir() -> Path:
    """Local corpus directory (used by the filesystem store)."""
    configured = _env("KNOWLEDGE_FORMATS_ROOT")
    return Path(configured) if configured else base_dir() / "corpus"


def state_path() -> Path:
    return base_dir() / "state.json"


def index_path() -> Path:
    return base_dir() / "index.sqlite3"


def jobs_path() -> Path:
    return base_dir() / "jobs.sqlite3"


def build_connector(store: str | None = None) -> Connector:
    """Build the configured connector: local corpus, GCS or Azure."""
    choice = (store or _env("KNOWLEDGE_FORMATS_STORE") or "filesystem").lower()
    prefix = _env("KNOWLEDGE_FORMATS_PREFIX") or ""

    if choice in {"filesystem", "local", "fs"}:
        return LocalCorpusConnector(ensure_corpus(corpus_dir()), source_id=SOURCE_ID)

    if choice == "gcs":
        bucket = _env("KNOWLEDGE_FORMATS_BUCKET")
        if not bucket:
            raise ConfigError(
                "KNOWLEDGE_FORMATS_STORE=gcs needs KNOWLEDGE_FORMATS_BUCKET"
            )
        return GcsConnector(
            bucket,
            prefix=prefix,
            source_id=SOURCE_ID,
            extensions=SUPPORTED_EXTENSIONS,
        )

    if choice == "azure":
        container = _env("KNOWLEDGE_FORMATS_CONTAINER")
        if not container:
            raise ConfigError(
                "KNOWLEDGE_FORMATS_STORE=azure needs KNOWLEDGE_FORMATS_CONTAINER"
            )
        connection = _env("KNOWLEDGE_FORMATS_AZURE_CONNECTION")
        account_url = _env("KNOWLEDGE_FORMATS_AZURE_ACCOUNT_URL")
        if not connection and not account_url:
            raise ConfigError(
                "KNOWLEDGE_FORMATS_STORE=azure needs "
                "KNOWLEDGE_FORMATS_AZURE_CONNECTION or "
                "KNOWLEDGE_FORMATS_AZURE_ACCOUNT_URL"
            )
        return AzureBlobConnector(
            container,
            prefix=prefix,
            source_id=SOURCE_ID,
            extensions=SUPPORTED_EXTENSIONS,
            connection_string=connection,
            account_url=account_url,
        )

    raise ConfigError(f"unknown store {choice!r}; use filesystem, gcs or azure")


def build_pipeline(
    connector: Connector | None = None,
    *,
    index: Indexer | None = None,
    embedder: Embedder | None = None,
    offload: OffloadPolicy | None = None,
) -> KnowledgePipeline:
    """One pipeline over the configured connector.

    Parsers run off the event loop by default (`OffloadPolicy`), which matters
    when this pipeline is mounted in a web process. A worker that already
    isolated itself in a process can pass ``OffloadMode.INLINE`` instead.
    """
    return KnowledgePipeline(
        connector if connector is not None else build_connector(),
        chunker=SectionsChunker(
            max_tokens=CHUNK_MAX_TOKENS,
            overlap=CHUNK_OVERLAP,
        ),
        embedder=embedder or HashEmbedder(dimensions=EMBEDDING_DIMENSIONS),
        index=index if index is not None else SqliteIndex(str(index_path())),
        offload=offload
        or OffloadPolicy(
            io=OffloadMode.THREAD,
            parsers=OffloadMode.THREAD,
        ),
    )


def build_registered_pipeline() -> KnowledgePipeline:
    """Factory used by ``reactifact knowledge sync`` and by the demo runner."""
    return build_pipeline()


REGISTRY = {SOURCE_ID: build_registered_pipeline}


def run_ingest(
    *,
    source: str = SOURCE_ID,
    worker: str | None = None,
) -> list[IngestReport]:
    """Run one incremental ingest through the ledger (the CLI's code path)."""
    ledger = SqliteJobLedger(jobs_path())
    return run_specs_sync(
        [
            IngestSpec(
                source_id=source,
                incremental=True,
                state_path=str(state_path()),
            )
        ],
        DictRegistry(REGISTRY),
        ledger=ledger,
        worker=worker or f"knowledge-formats@{socket.gethostname()}",
    )


__all__ = [
    "CHUNK_MAX_TOKENS",
    "CHUNK_OVERLAP",
    "EMBEDDING_DIMENSIONS",
    "REGISTRY",
    "SOURCE_ID",
    "base_dir",
    "build_connector",
    "build_pipeline",
    "build_registered_pipeline",
    "corpus_dir",
    "index_path",
    "jobs_path",
    "run_ingest",
    "state_path",
]
