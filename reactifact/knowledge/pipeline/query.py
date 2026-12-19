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

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from ...observe import (
    OperationKind,
    current_run_tracer,
    instrument_embedder,
    instrument_indexer,
)
from ..diversity import MMR, mmr_select
from ..embed import Embedder
from ..errors import ConfigError
from ..indexes import (
    Indexer,
    KeywordIndexer,
    reciprocal_rank_fusion,
)
from ..models import (
    Chunk,
    SearchHit,
)
from ..rerank import RerankFn, apply_rerank
from .state import _accepts

if TYPE_CHECKING:
    from . import KnowledgePipeline

_CANDIDATE_FACTOR = 4


def _retrieval_attributes(
    *,
    query_text: str,
    top_k: int,
    hybrid: bool,
    source_id: str | None,
    filters: Mapping[str, str] | None,
    min_score: float | None,
    max_per_document: int | None,
    principals: Sequence[str] | None,
    rerank: RerankFn | None,
    mmr: MMR | None,
) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "top_k": top_k,
        "hybrid": hybrid,
        "rerank": rerank is not None,
        "mmr": mmr is not None,
    }
    if query_text:
        attributes["query"] = query_text
    if source_id:
        attributes["source_id"] = source_id
    if filters:
        attributes["filters"] = dict(filters)
    if min_score is not None:
        attributes["min_score"] = min_score
    if max_per_document is not None:
        attributes["max_per_document"] = max_per_document
    if principals is not None:
        attributes["principals_count"] = len(principals)
    return attributes


async def query(
    pipeline: KnowledgePipeline | Indexer,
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
    source_id: str | None = None,
    embedder: Embedder | None = None,
) -> list[SearchHit]:
    """Retrieve chunks by text, using the pipeline's embedder and index.

    A `KnowledgePipeline` scopes retrieval to its own `source_id`; pass
    `source_id=` to target another source in the same index, or pass a bare
    `Indexer` plus `embedder=` to query it directly.

    `min_score` filters dense cosine results only. Hybrid scores are
    rank-fusion scores (much smaller, not similarities), so combining it with
    `hybrid=True` raises `ConfigError` instead of silently dropping results.

    `max_per_document` caps how many chunks of the same document reach the
    result (documents are identified by `document_id`/`documentId` metadata,
    falling back to `source_uri`). `mmr` re-ranks over-fetched candidates by
    relevance *and* novelty, reusing the pipeline's embedder; it runs after
    `min_score`/`max_per_document` and before `rerank`. `rerank` runs last,
    receives candidates (``top_k * 4``) and the final `top_k`, and may reorder
    or filter them. It is synchronous or asynchronous. Exceptions propagate:
    this is application code, and silently falling back to the original order
    would make a relevance regression invisible. Callers that need best-effort
    retrieval can wrap their reranker in a `try/except`.
    """
    if not text.strip():
        raise ConfigError("query text must not be empty")
    _validate_query(top_k, min_score, hybrid, max_per_document)
    index, resolved_source_id = _resolve_query_target(pipeline, source_id)
    index = cast("Indexer", instrument_indexer(index))
    resolved_embedder = embedder
    from .core import KnowledgePipeline

    if isinstance(pipeline, KnowledgePipeline):
        resolved_embedder = embedder or pipeline.embedder
    if resolved_embedder is None:
        raise ConfigError(
            "query needs an embedder; pass embedder= when querying a bare index"
        )
    resolved_embedder = cast("Embedder", instrument_embedder(resolved_embedder))
    tracer = current_run_tracer()
    attributes = _retrieval_attributes(
        query_text=text,
        top_k=top_k,
        hybrid=hybrid,
        source_id=resolved_source_id,
        filters=filters,
        min_score=min_score,
        max_per_document=max_per_document,
        principals=principals,
        rerank=rerank,
        mmr=mmr,
    )
    scope = (
        tracer.start_operation(
            OperationKind.RETRIEVAL,
            "knowledge.query",
            attributes=attributes,
        )
        if tracer is not None
        else None
    )
    try:
        vector = await resolved_embedder.embed(
            Chunk(text=text, source_uri="knowledge:query")
        )
        hits = await _retrieve(
            index,
            vector,
            text=text,
            top_k=top_k,
            filters=filters,
            hybrid=hybrid,
            principals=principals,
            min_score=min_score,
            rerank=rerank,
            max_per_document=max_per_document,
            mmr=mmr,
            source_id=resolved_source_id,
            embedder=resolved_embedder,
        )
    except Exception as exc:
        if scope is not None:
            scope.finish(ok=False, error=f"{type(exc).__name__}: {exc}")
        raise
    if scope is not None:
        scope.finish(attributes={"hits": len(hits)})
    return hits


async def query_by_vector(
    pipeline: KnowledgePipeline | Indexer,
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
    source_id: str | None = None,
    embedder: Embedder | None = None,
) -> list[SearchHit]:
    """Retrieve chunks for an already computed query vector.

    Use this when the embedding comes from elsewhere (a cache, another model,
    or a caller that wants the same vector for several indexes). `query_text`
    is required for `hybrid=True` (BM25 needs the words) and for `rerank=`
    (the reranker needs the query); `embedder=` is required for `mmr`, which
    embeds the candidate texts to measure diversity.
    """
    if not vector:
        raise ConfigError("query vector must not be empty")
    _validate_query(top_k, min_score, hybrid, max_per_document)
    if hybrid and not query_text:
        raise ConfigError(
            "hybrid=True with query_by_vector requires query_text for BM25"
        )
    if rerank is not None and not query_text:
        raise ConfigError("rerank with query_by_vector requires query_text")
    if mmr is not None and embedder is None:
        raise ConfigError("mmr with query_by_vector requires embedder=")
    index, resolved_source_id = _resolve_query_target(pipeline, source_id)
    index = cast("Indexer", instrument_indexer(index))
    if embedder is not None:
        embedder = cast("Embedder", instrument_embedder(embedder))
    tracer = current_run_tracer()
    attributes = _retrieval_attributes(
        query_text=query_text or "",
        top_k=top_k,
        hybrid=hybrid,
        source_id=resolved_source_id,
        filters=filters,
        min_score=min_score,
        max_per_document=max_per_document,
        principals=principals,
        rerank=rerank,
        mmr=mmr,
    )
    scope = (
        tracer.start_operation(
            OperationKind.RETRIEVAL,
            "knowledge.query_by_vector",
            attributes=attributes,
        )
        if tracer is not None
        else None
    )
    try:
        hits = await _retrieve(
            index,
            vector,
            text=query_text or "",
            top_k=top_k,
            filters=filters,
            hybrid=hybrid,
            principals=principals,
            min_score=min_score,
            rerank=rerank,
            max_per_document=max_per_document,
            mmr=mmr,
            source_id=resolved_source_id,
            embedder=embedder,
        )
    except Exception as exc:
        if scope is not None:
            scope.finish(ok=False, error=f"{type(exc).__name__}: {exc}")
        raise
    if scope is not None:
        scope.finish(attributes={"hits": len(hits)})
    return hits


def _resolve_query_target(
    pipeline: KnowledgePipeline | Indexer,
    source_id: str | None,
) -> tuple[Indexer, str | None]:
    from .core import KnowledgePipeline

    if isinstance(pipeline, KnowledgePipeline):
        if pipeline.index is None:
            raise ConfigError("query requires an index")
        return pipeline.index, (pipeline.source_id if source_id is None else source_id)
    return pipeline, source_id


def _validate_query(
    top_k: int,
    min_score: float | None,
    hybrid: bool,
    max_per_document: int | None,
) -> None:
    if top_k < 1:
        raise ConfigError("top_k must be >= 1")
    if max_per_document is not None and max_per_document < 1:
        raise ConfigError("max_per_document must be >= 1")
    if min_score is not None and hybrid:
        raise ConfigError(
            "min_score is a dense-cosine threshold and cannot be combined "
            "with hybrid=True (RRF scores are ranks, not similarities)"
        )


def _document_key(hit: SearchHit) -> str:
    for name in ("document_id", "documentId"):
        value = hit.metadata.get(name)
        if value:
            return str(value)
    return hit.source_uri


def _limit_per_document(
    hits: Sequence[SearchHit],
    limit: int,
) -> list[SearchHit]:
    counts: dict[str, int] = {}
    kept: list[SearchHit] = []
    for hit in hits:
        key = _document_key(hit)
        count = counts.get(key, 0)
        if count >= limit:
            continue
        counts[key] = count + 1
        kept.append(hit)
    return kept


def _ranked(
    hits: Sequence[SearchHit],
    field: str,
) -> list[SearchHit]:
    """Annotate a backend's ranked list with 1-based positions."""
    return [hit.model_copy(update={field: rank}) for rank, hit in enumerate(hits, 1)]


async def _retrieve(
    index: Indexer,
    vector: Sequence[float],
    *,
    text: str,
    top_k: int,
    filters: Mapping[str, str] | None,
    hybrid: bool,
    principals: Sequence[str] | None,
    min_score: float | None,
    rerank: RerankFn | None,
    max_per_document: int | None,
    mmr: MMR | None,
    source_id: str | None,
    embedder: Embedder | None,
) -> list[SearchHit]:
    over_fetch = (
        hybrid or rerank is not None or max_per_document is not None or mmr is not None
    )
    candidate_k = top_k * _CANDIDATE_FACTOR if over_fetch else top_k
    search_kwargs: dict[str, Any] = {
        "top_k": candidate_k,
        "filters": filters,
        "principals": principals,
    }
    if _accepts(index.search, "source_id"):
        search_kwargs["source_id"] = source_id
    dense = _ranked(await index.search(list(vector), **search_kwargs), "dense_rank")
    if not hybrid:
        hits = dense
    else:
        if not isinstance(getattr(index, "_inner", index), KeywordIndexer):
            raise ConfigError(
                "hybrid=True requires an index with keyword_search; "
                "use hybrid=False for a dense-only index"
            )
        keyword_index = cast("KeywordIndexer", index)
        keyword_kwargs: dict[str, Any] = {
            "top_k": candidate_k,
            "filters": filters,
            "principals": principals,
        }
        if _accepts(keyword_index.keyword_search, "source_id"):
            keyword_kwargs["source_id"] = source_id
        keyword_hits = _ranked(
            await keyword_index.keyword_search(text, **keyword_kwargs),
            "keyword_rank",
        )
        hits = reciprocal_rank_fusion(dense, keyword_hits)
    if min_score is not None and not hybrid:
        hits = [hit for hit in hits if hit.score >= min_score]
    if max_per_document is not None:
        hits = _limit_per_document(hits, max_per_document)
    if mmr is not None:
        if embedder is None:
            raise ConfigError("mmr requires an embedder")
        if hits:
            vectors = await embedder.embed_batch(
                [Chunk(text=hit.text, source_uri="knowledge:mmr") for hit in hits]
            )
            hits = mmr_select(
                vector,
                hits,
                vectors,
                limit=candidate_k,
                lambda_=mmr.lambda_,
            )
    if rerank is not None:
        hits = await apply_rerank(rerank, text, hits, top_k)
    return hits[:top_k]
