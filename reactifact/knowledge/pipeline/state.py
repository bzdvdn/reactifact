"""Code-first knowledge pipeline: connector -> extract -> chunk -> embed -> index.

There is deliberately no YAML loader, CLI, plugin registry or type-string
factory. A pipeline is an ordinary object built from collaborators:

    pipeline = KnowledgePipeline(
        connector,
        chunker=SectionsChunker(max_tokens=400, overlap=60),
        embedder=ProviderEmbedder(resources.embedder),
        index=QdrantIndex(url, "knowledge"),
    )
    report = await pipeline.run(incremental=True, state_path="state.json")
    hits = await query(pipeline, "how do I install it?", top_k=5, hybrid=True)

The execution model is fixed and linear — this is ingestion, not agent
orchestration. `reactifact.knowledge.bridge` exposes the optional adapters
into `reactifact.Source` / `reactifact.Step`.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ...capture import CaptureStore
from ..archive import DocumentArchive
from ..chunk import Chunker
from ..connectors import Connector
from ..docstore import DocEntry, DocStore
from ..embed import Embedder
from ..errors import IngestCancelled
from ..extract import Extractor
from ..indexes import (
    Indexer,
)
from ..models import (
    Chunk,
    DocumentMeta,
    RawDocument,
)
from ..offload import OffloadPolicy
from .reports import IngestFailure, IngestProgress


@dataclass
class _RunState:
    source_id: str
    signature: str
    connector: Connector
    extractor: Extractor
    chunker: Chunker
    embedder: Embedder
    index: Indexer | None
    docstore: DocStore | None
    archive: DocumentArchive | None
    acl: list[str] | None
    on_error: str = "fail_fast"
    on_progress: Callable[[IngestProgress], None] | None = None
    document_concurrency: int = 1
    batch_size: int | None = None
    offload: OffloadPolicy = field(default_factory=OffloadPolicy)
    should_cancel: Callable[[], bool] | None = None
    capture: bool = False
    capture_store: CaptureStore | None = None
    use_listing: bool = False
    wanted: set[str] = field(default_factory=set)
    uri_by_meta: dict[str, DocumentMeta] = field(default_factory=dict)
    artifacts: list[RawDocument] = field(default_factory=list)
    current: dict[str, str] = field(default_factory=dict)
    entries: dict[str, DocEntry] = field(default_factory=dict)
    pending: list[tuple[Chunk, str]] = field(default_factory=list)
    vectors: list[list[float]] = field(default_factory=list)
    documents: int = 0
    indexed: int = 0
    changed: int = 0
    skipped: int = 0
    deleted: int = 0
    failed: int = 0
    failures: list[IngestFailure] = field(default_factory=list)

    @property
    def embed_cache_hits(self) -> int:
        return int(getattr(self.embedder, "cache_hits", 0))

    @property
    def embed_cache_misses(self) -> int:
        return int(getattr(self.embedder, "cache_misses", 0))


def _progress(state: _RunState, stage: str, uri: str | None = None) -> None:
    if state.on_progress is None:
        return
    state.on_progress(
        IngestProgress(
            source_id=state.source_id,
            stage=stage,
            uri=uri,
            documents=state.documents,
            chunks=state.indexed,
            failed=state.failed,
        )
    )


def _check_cancel(state: _RunState) -> None:
    if state.should_cancel is not None and state.should_cancel():
        raise IngestCancelled(f"ingest cancelled for {state.source_id}")


def _accepts(target: Any, name: str) -> bool:
    """Whether a collaborator's callable accepts a keyword argument."""
    try:
        parameters = inspect.signature(target).parameters
    except (TypeError, ValueError):
        return True
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _signature(value: object | None) -> str | None:
    if value is None:
        return None
    explicit = getattr(value, "signature", None)
    if isinstance(explicit, str):
        return explicit
    attrs = {
        key: item
        for key, item in vars(value).items()
        if not key.startswith("_")
        and isinstance(item, (str, int, float, bool, type(None)))
    }
    kind = f"{type(value).__module__}.{type(value).__qualname__}"
    return f"{kind}:{json.dumps(attrs, sort_keys=True)}"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
