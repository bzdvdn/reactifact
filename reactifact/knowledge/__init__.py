"""Code-first knowledge ingestion and retrieval for reactifact.

This subpackage is an optional capability layer: it never gets imported by
`reactifact` core. Build a pipeline from explicit collaborators and reuse the
core embedder already wired into `RuntimeResources`::

    from reactifact import RuntimeResources
    from reactifact.providers import embedder_from_env
    from reactifact.knowledge import (
        KnowledgePipeline, ProviderEmbedder, SectionsChunker, SqliteIndex,
    )

    resources = RuntimeResources(embedder=embedder_from_env())
    pipeline = KnowledgePipeline(
        connector,
        chunker=SectionsChunker(max_tokens=400, overlap=60),
        embedder=ProviderEmbedder(resources.embedder),
        index=SqliteIndex("knowledge.db"),
    )
    report = await pipeline.run(incremental=True)

There is no YAML loader, CLI, plugin registry or type-string factory: a
connector is an object, and configuration is ordinary Python.
"""

from __future__ import annotations

from .archive import (
    DocumentArchive,
    PostgresDocumentArchive,
    SqliteDocumentArchive,
)
from .bridge import (
    IndexSource,
    IngestReportArtifact,
    IngestRequest,
    IngestStep,
    document_text,
)
from .chunk import AutoChunker, Chunker, SectionsChunker, SizeChunker
from .connectors import (
    AzureBlobConnector,
    ConfluenceConnector,
    Connector,
    FilesystemConnector,
    GcsConnector,
    GitLabConnector,
    HttpConnector,
    InMemoryConnector,
    ListingConnector,
    S3Connector,
)
from .diversity import MMR, mmr_select
from .docstore import (
    DocEntry,
    DocStore,
    JsonDocStore,
    RunRecord,
    SqliteDocStore,
)
from .embed import (
    CachingEmbedder,
    Embedder,
    EmbeddingCache,
    FileEmbeddingCache,
    HashEmbedder,
    InMemoryEmbeddingCache,
    ProviderEmbedder,
    cache_key,
)
from .errors import (
    ConfigError,
    IngestCancelled,
    KnowledgeError,
    PipelineError,
    SourceError,
)
from .eval import (
    cases_from_dataset,
    chunk_key,
    document_key,
    evaluate_pipeline,
)
from .extract import (
    AutoExtractor,
    CsvExtractor,
    DocxExtractor,
    Extractor,
    HtmlExtractor,
    JsonExtractor,
    MarkdownExtractor,
    PdfExtractor,
    PptxExtractor,
    XlsxExtractor,
    XmlExtractor,
)
from .indexes import (
    BatchIndexer,
    ChromaIndex,
    CountableIndex,
    Indexer,
    KeywordIndexer,
    MemoryIndex,
    PgVectorIndex,
    QdrantIndex,
    SqliteIndex,
    assert_index_contract,
    reciprocal_rank_fusion,
)
from .ledger import (
    IngestSpec,
    JobLedger,
    JobRecord,
    JobStatus,
    NullLedger,
    PostgresJobLedger,
    SqliteJobLedger,
)
from .models import (
    CCT_SCHEMA_VERSION,
    Chunk,
    Document,
    DocumentMeta,
    IngestStatus,
    RawDocument,
    SearchHit,
    Section,
    content_hash,
)
from .offload import (
    DEFAULT_IO_OFFLOAD,
    DEFAULT_PARSER_OFFLOAD,
    OffloadMode,
    OffloadPolicy,
    run_blocking,
    run_cpu,
    run_with,
)
from .pipeline import (
    IngestFailure,
    IngestJob,
    IngestProgress,
    IngestReport,
    KnowledgePipeline,
    PipelineResult,
    ingest_all,
    ingest_all_sync,
    query,
    query_by_vector,
    run,
)
from .rerank import (
    DEFAULT_RERANK_SYSTEM,
    RERANK_OUTPUT_CONTRACT,
    RerankFn,
    RerankPrompt,
    RerankResult,
    apply_rerank,
    llm_reranker,
    render_rerank_prompt,
)
from .scheduling import KnowledgeRefresher, RefreshFn
from .tasks import (
    DictRegistry,
    FailureKind,
    PipelineRegistry,
    failure_kind,
    run_specs,
    run_specs_sync,
)

__all__ = [
    "AutoChunker",
    "AutoExtractor",
    "AzureBlobConnector",
    "BatchIndexer",
    "CountableIndex",
    "CCT_SCHEMA_VERSION",
    "CachingEmbedder",
    "CsvExtractor",
    "ChromaIndex",
    "Chunk",
    "Chunker",
    "ConfigError",
    "Connector",
    "ConfluenceConnector",
    "DEFAULT_RERANK_SYSTEM",
    "DEFAULT_IO_OFFLOAD",
    "DEFAULT_PARSER_OFFLOAD",
    "DictRegistry",
    "DocEntry",
    "DocStore",
    "DocumentArchive",
    "PostgresDocumentArchive",
    "SqliteDocumentArchive",
    "JsonDocStore",
    "Document",
    "DocumentMeta",
    "document_text",
    "DocxExtractor",
    "Embedder",
    "EmbeddingCache",
    "Extractor",
    "FailureKind",
    "FilesystemConnector",
    "GcsConnector",
    "GitLabConnector",
    "FileEmbeddingCache",
    "HashEmbedder",
    "HtmlExtractor",
    "HttpConnector",
    "InMemoryConnector",
    "InMemoryEmbeddingCache",
    "IndexSource",
    "Indexer",
    "IngestCancelled",
    "IngestFailure",
    "IngestJob",
    "IngestProgress",
    "IngestReport",
    "IngestReportArtifact",
    "IngestRequest",
    "IngestSpec",
    "IngestStatus",
    "IngestStep",
    "JobLedger",
    "JobRecord",
    "JobStatus",
    "JsonExtractor",
    "KeywordIndexer",
    "KnowledgeError",
    "KnowledgePipeline",
    "KnowledgeRefresher",
    "ListingConnector",
    "assert_index_contract",
    "MarkdownExtractor",
    "MMR",
    "NullLedger",
    "OffloadMode",
    "OffloadPolicy",
    "PgVectorIndex",
    "PipelineRegistry",
    "PostgresJobLedger",
    "SqliteJobLedger",
    "failure_kind",
    "mmr_select",
    "run_blocking",
    "run_cpu",
    "run_specs",
    "run_specs_sync",
    "run_with",
    "MemoryIndex",
    "PipelineError",
    "PgVectorIndex",
    "PdfExtractor",
    "PptxExtractor",
    "PipelineResult",
    "ProviderEmbedder",
    "RERANK_OUTPUT_CONTRACT",
    "RerankFn",
    "RerankPrompt",
    "RerankResult",
    "XlsxExtractor",
    "XmlExtractor",
    "QdrantIndex",
    "RawDocument",
    "RunRecord",
    "S3Connector",
    "SqliteDocStore",
    "SearchHit",
    "Section",
    "SectionsChunker",
    "SizeChunker",
    "SourceError",
    "SqliteIndex",
    "apply_rerank",
    "cache_key",
    "llm_reranker",
    "content_hash",
    "cases_from_dataset",
    "chunk_key",
    "document_key",
    "evaluate_pipeline",
    "ingest_all",
    "ingest_all_sync",
    "query",
    "query_by_vector",
    "reciprocal_rank_fusion",
    "render_rerank_prompt",
    "run",
]
