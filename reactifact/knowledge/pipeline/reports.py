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

from dataclasses import dataclass, field
from typing import Any

from ..models import (
    IngestStatus,
)


@dataclass(frozen=True)
class IngestFailure:
    """One document that could not be extracted/indexed."""

    uri: str
    stage: str
    error: str
    #: Failed `SourceCapture` (status/error/raw digest) when capture is enabled.
    capture: dict[str, Any] | None = None


@dataclass(frozen=True)
class IngestProgress:
    """A progress event emitted by `KnowledgePipeline.run(on_progress=...)`."""

    source_id: str
    stage: str
    uri: str | None = None
    documents: int = 0
    chunks: int = 0
    failed: int = 0


@dataclass
class IngestReport:
    """Summary of one knowledge pipeline run."""

    documents_ingested: int
    chunks_indexed: int
    source_id: str = ""
    duration_ms: float = 0.0
    embed_cache_hits: int = 0
    embed_cache_misses: int = 0
    documents_changed: int = 0
    documents_skipped: int = 0
    documents_deleted: int = 0
    documents_failed: int = 0
    failures: list[IngestFailure] = field(default_factory=list)
    #: Fatal run error. `pipeline.run()` raises instead of setting this; an
    #: orchestrator such as `ingest_all` uses it to report a failed source.
    error: str | None = None
    #: Set by a scheduler/ledger when another run of the same source is active.
    skipped: bool = False
    reason: str = ""

    @property
    def status(self) -> IngestStatus:
        """`ok` with no failed documents, `partial` if some failed, else
        `failed` when the whole run errored or every document failed."""
        if self.skipped:
            return IngestStatus.SKIPPED
        if self.error:
            return IngestStatus.FAILED
        if self.documents_failed <= 0:
            return IngestStatus.OK
        if self.documents_ingested > self.documents_failed:
            return IngestStatus.PARTIAL
        return IngestStatus.FAILED


PipelineResult = IngestReport
