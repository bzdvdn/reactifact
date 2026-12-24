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

import asyncio
import hashlib
import json
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, cast

from ...capture import CaptureStore
from ...observe import instrument_embedder, instrument_indexer
from ...providers import EmbeddingProvider
from .._closers import aclose_of
from ..archive import DocumentArchive
from ..chunk import AutoChunker, Chunker
from ..connectors import Connector
from ..diversity import MMR
from ..docstore import DocStore, JsonDocStore, RunRecord
from ..embed import Embedder, ProviderEmbedder
from ..errors import ConfigError
from ..extract import AutoExtractor, Extractor
from ..indexes import (
    Indexer,
)
from ..models import (
    SearchHit,
)
from ..offload import OffloadPolicy
from ..rerank import RerankFn
from .ingest import (
    _commit,
    _fetch,
    _process_batches,
    _reconcile,
    _run_batch,
)
from .query import query, query_by_vector
from .reports import IngestProgress, IngestReport
from .state import _now_iso, _progress, _RunState, _signature

_RUN_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _run_lock(pipeline: KnowledgePipeline, docstore: DocStore | None) -> asyncio.Lock:
    """Serialize ingestion per `(state_path, source_id)` within the process.

    Cross-process runs still need an external lock; the contract is one writer
    per source at a time.
    """
    if docstore is None:
        return pipeline._run_lock
    key = f"{docstore.path.resolve()}::{pipeline.source_id}"
    lock = _RUN_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _RUN_LOCKS[key] = lock
    return lock


class KnowledgePipeline:
    """A linear ingestion pipeline built from explicit collaborators."""

    def __init__(
        self,
        connector: Connector,
        *,
        embedder: Embedder,
        extractor: Extractor | None = None,
        chunker: Chunker | None = None,
        index: Indexer | None = None,
        archive: DocumentArchive | None = None,
        offload: OffloadPolicy | None = None,
        source_id: str | None = None,
        acl: Sequence[str] | None = None,
        document_concurrency: int = 1,
        capture: bool = False,
        capture_store: CaptureStore | None = None,
    ) -> None:
        self.connector = connector
        resolved_source_id = source_id or getattr(connector, "source_id", None)
        if not resolved_source_id:
            raise ConfigError(
                "connector must expose a non-empty `source_id`, or pass "
                "source_id= to KnowledgePipeline"
            )
        self.source_id = str(resolved_source_id)
        self.offload = offload or OffloadPolicy()
        self.extractor = extractor or AutoExtractor(self.offload)
        self.chunker = chunker or AutoChunker()
        self.embedder = embedder
        self.index = index
        self.archive = archive
        self.acl = list(acl) if acl else None
        if document_concurrency < 1:
            raise ConfigError("document_concurrency must be >= 1")
        self.document_concurrency = document_concurrency
        #: Pin raw-source/extractor metadata on every extracted Document.
        self.capture = bool(capture or capture_store is not None)
        self.capture_store = capture_store
        self._run_lock = asyncio.Lock()

    @classmethod
    def from_resources(
        cls,
        resources: Any,
        connector: Connector,
        **kwargs: Any,
    ) -> KnowledgePipeline:
        """Build from a core `RuntimeResources`, reusing its embedder.

        Keeps one provider/settings surface for the whole application instead
        of a second knowledge-specific configuration layer.
        """
        if "embedder" in kwargs:
            return cls(connector, **kwargs)
        embedder: EmbeddingProvider | None = getattr(resources, "embedder", None)
        if embedder is None:
            raise ConfigError(
                "RuntimeResources.embedder is not configured; pass "
                "embedder= or wire one into RuntimeResources"
            )
        kwargs["embedder"] = ProviderEmbedder(embedder)
        return cls(connector, **kwargs)

    def signature(self) -> str:
        """Fingerprint of transformation settings (not content)."""
        payload = {
            "source_id": self.source_id,
            "extractor": _signature(self.extractor),
            "chunker": _signature(self.chunker),
            "embedder": _signature(self.embedder),
            "index": _signature(self.index),
            "acl": self.acl,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()

    async def run(
        self,
        *,
        incremental: bool = False,
        state_path: str | Path | None = None,
        docstore: DocStore | None = None,
        on_error: Literal["fail_fast", "collect"] = "fail_fast",
        on_progress: Callable[[IngestProgress], None] | None = None,
        batch_size: int | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> IngestReport:
        """Run the pipeline once.

        With `incremental=True` (or an explicit `docstore`), unchanged
        documents are skipped. A connector failure aborts the run *before*
        reconciliation, so a transient outage never makes the corpus look
        deleted.

        `on_error="collect"` keeps a failed document out of the committed
        state and continues with the rest; the failures are returned in
        `IngestReport.failures`. `"fail_fast"` (default) preserves the old
        abort-on-first-error behavior. `on_progress` receives `IngestProgress`
        events for long ingestion jobs.

        `batch_size` processes documents in bounded batches (fetch, extract,
        embed, upsert) instead of holding every chunk and vector in memory; it
        is most effective with a `ListingConnector`, which can fetch one batch
        of URIs at a time. State is still committed once, after the whole run.
        """
        if on_error not in {"fail_fast", "collect"}:
            raise ConfigError("on_error must be 'fail_fast' or 'collect'")
        if batch_size is not None and batch_size < 1:
            raise ConfigError("batch_size must be >= 1")
        store = docstore
        if store is None and incremental:
            path = Path(state_path) if state_path else JsonDocStore.default_path()
            store = JsonDocStore(path)
        async with _run_lock(self, store):
            started = time.monotonic()
            signature = self.signature()
            try:
                report = await self._execute(
                    store,
                    signature,
                    on_error,
                    on_progress,
                    batch_size,
                    should_cancel,
                )
            except Exception as exc:
                if store is not None:
                    store.record_run(
                        self.source_id,
                        RunRecord(
                            at=_now_iso(),
                            ok=False,
                            error=str(exc),
                            duration_seconds=time.monotonic() - started,
                        ),
                    )
                raise
            if store is not None:
                store.record_run(
                    self.source_id,
                    RunRecord(
                        at=_now_iso(),
                        ok=True,
                        duration_seconds=time.monotonic() - started,
                        documents=report.documents_ingested,
                        chunks=report.chunks_indexed,
                        changed=report.documents_changed,
                        skipped=report.documents_skipped,
                        deleted=report.documents_deleted,
                        embed_cache_hits=report.embed_cache_hits,
                        embed_cache_misses=report.embed_cache_misses,
                    ),
                )
            report.source_id = self.source_id
            report.duration_ms = (time.monotonic() - started) * 1000.0
            return report

    async def query(
        self,
        text: str,
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        hybrid: bool = False,
        principals: Sequence[str] | None = None,
        min_score: float | None = None,
        rerank: RerankFn | None = None,
        max_per_document: int | None = None,
        mmr: MMR | None = None,
        embedder: Embedder | None = None,
    ) -> list[SearchHit]:
        """Retrieve the closest chunks to `text`, optionally reranked."""
        return await query(
            self,
            text,
            top_k=top_k,
            filters=filters,
            hybrid=hybrid,
            principals=principals,
            min_score=min_score,
            rerank=rerank,
            max_per_document=max_per_document,
            mmr=mmr,
            embedder=embedder,
        )

    async def query_by_vector(
        self,
        vector: Sequence[float],
        *,
        query_text: str | None = None,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        hybrid: bool = False,
        principals: Sequence[str] | None = None,
        min_score: float | None = None,
        rerank: RerankFn | None = None,
        max_per_document: int | None = None,
        mmr: MMR | None = None,
        embedder: Embedder | None = None,
    ) -> list[SearchHit]:
        """Retrieve the closest chunks to an already computed vector."""
        return await query_by_vector(
            self,
            vector,
            query_text=query_text,
            top_k=top_k,
            filters=filters,
            hybrid=hybrid,
            principals=principals,
            min_score=min_score,
            rerank=rerank,
            max_per_document=max_per_document,
            mmr=mmr,
            embedder=embedder or self.embedder,
        )

    async def aclose(self) -> None:
        """Close owned HTTP clients, if the collaborators expose `aclose`."""
        for collaborator in (self.connector, self.index, self.embedder, self.archive):
            closer = aclose_of(collaborator)
            if closer is not None:
                await closer()

    async def _execute(
        self,
        docstore: DocStore | None,
        signature: str,
        on_error: str,
        on_progress: Callable[[IngestProgress], None] | None,
        batch_size: int | None,
        should_cancel: Callable[[], bool] | None,
    ) -> IngestReport:
        state = _RunState(
            source_id=self.source_id,
            signature=signature,
            connector=self.connector,
            extractor=self.extractor,
            chunker=self.chunker,
            embedder=cast("Embedder", instrument_embedder(self.embedder)),
            index=cast("Indexer | None", instrument_indexer(self.index)),
            docstore=docstore,
            archive=self.archive,
            acl=self.acl,
            on_error=on_error,
            on_progress=on_progress,
            document_concurrency=self.document_concurrency,
            batch_size=batch_size,
            offload=self.offload,
            should_cancel=should_cancel,
            capture=self.capture,
            capture_store=self.capture_store,
        )
        _progress(state, "start")
        await _fetch(state)
        _progress(state, "fetch")
        if batch_size is not None:
            await _process_batches(state)
        else:
            await _run_batch(state)
        await _reconcile(state)
        _progress(state, "reconcile")
        await _commit(state)
        _progress(state, "done")
        return IngestReport(
            documents_ingested=state.documents,
            chunks_indexed=state.indexed,
            embed_cache_hits=state.embed_cache_hits,
            embed_cache_misses=state.embed_cache_misses,
            documents_changed=state.changed,
            documents_skipped=state.skipped,
            documents_deleted=state.deleted,
            documents_failed=state.failed,
            failures=list(state.failures),
        )


def run(
    pipeline: KnowledgePipeline,
    *,
    incremental: bool = False,
    state_path: str | Path | None = None,
    docstore: DocStore | None = None,
    on_error: Literal["fail_fast", "collect"] = "fail_fast",
    on_progress: Callable[[IngestProgress], None] | None = None,
    batch_size: int | None = None,
) -> IngestReport:
    """Synchronous convenience wrapper around `KnowledgePipeline.run`."""
    return asyncio.run(
        pipeline.run(
            incremental=incremental,
            state_path=state_path,
            docstore=docstore,
            on_error=on_error,
            on_progress=on_progress,
            batch_size=batch_size,
        )
    )
