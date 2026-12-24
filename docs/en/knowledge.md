# Knowledge base

Every class and function on this page is rendered from its docstring in the
[knowledge API reference](../reference/knowledge.md). (optional layer)

`reactifact.knowledge` turns heterogeneous documents into a searchable index
without adding a second agent framework. It is **code-first**: a connector is
an object, configuration is ordinary Python, and there is no YAML loader,
plugin registry or type-string factory. The CLI is a thin runner over the same
objects.

The layer is intentionally separate from the reactive core. `reactifact` never
imports it; it imports core protocols and reuses the embedder already wired
into `RuntimeResources`:

```text
Connector -> RawDocument -> Document -> Chunk -> EmbeddingProvider -> Index
```

Install-time it is just the core package (`pip install "reactifact[knowledge]"`);
the extra adds no runtime dependencies. The bundled `examples/knowledge` demo
uses this layer for its text corpus; `examples/knowledge_formats` runs the
mixed-format, job-ledger and `/knowledge` path end to end.

## Source vs Connector

Two capabilities, two lifecycles:

| | `Source` (`reactifact.sources`) | `Connector` (`reactifact.knowledge`) |
| --- | --- | --- |
| When | query time, inside an agent | ingestion time, before queries |
| Does | `search(query)` + `resolve(ref)` | `fetch()` / `list_documents()` |
| Returns | `SourceRef` | `RawDocument` |
| Example | `CSVSource`, `WebSource` | `FilesystemConnector`, your API connector |

`IndexSource` is the bridge: it turns an already-built knowledge index into a
regular `Source` for `RuntimeResources.sources`.
## Build a pipeline

```python
from reactifact import RuntimeResources
from reactifact.knowledge import (
    KnowledgePipeline,
    ProviderEmbedder,
    SectionsChunker,
    SqliteIndex,
)
from reactifact.providers import embedder_from_env

resources = RuntimeResources(embedder=embedder_from_env())

pipeline = KnowledgePipeline(
    connector,
    chunker=SectionsChunker(max_tokens=400, overlap=60),
    embedder=ProviderEmbedder(resources.embedder),  # core provider
    index=SqliteIndex(".reactifact/knowledge.db"),
)

report = await pipeline.run(
    incremental=True,
    state_path=".reactifact/knowledge/state.json",
)
```

`ProviderEmbedder` accepts an optional `dimensions=`: every vector must have
that size and the count must match the chunks, so a model swap fails before
Qdrant/SQLite is written. The size is part of the embedder `signature`, so a
persistent embedding cache is not reused across dimension changes.

Pass the same size to the index (`QdrantIndex(..., dimensions=1536)` /
`SqliteIndex(..., dimensions=1536)` / `PgVectorIndex(..., dimensions=1536)` /
`ChromaIndex(..., dimensions=1536)`) to fail at the storage boundary too —
before any upsert and with an explicit "expected 1536" error.

`connector` is any object with a `source_id` and an async `fetch()` returning
`RawDocument`s. Add `list_documents()` and `fetch(uris=...)` to make
incremental runs skip downloading unchanged bodies:

```python
from reactifact.knowledge import DocumentMeta, RawDocument

class DocsConnector:
    source_id = "docs"

    async def list_documents(self) -> list[DocumentMeta]:
        ...

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        ...
```

`RawDocument.from_text(...)` is the common code-first helper. Metadata
(`documentId`, `sourceUrl`, `title`) is merged into every chunk, so citations
survive retrieval. Built-in chunkers also add `section_index`, `chunk_index`
and `heading` coordinates, which is enough to render and highlight a citation.

## Query

```python
hits = await pipeline.query(
    "how do I install it?",
    top_k=5,
    hybrid=True,          # dense + BM25, fused with Reciprocal Rank Fusion
    filters={"space": "ENG"},
    principals=["alice"], # optional ACL check
)
for hit in hits:
    print(hit.source_uri, hit.score, hit.text[:80])
```

Retrieval is scoped to the pipeline's `source_id`; in a shared index, another
source's chunks never leak into the result. Pass `source_id=` to query a
different source explicitly, or pass a bare index plus `embedder=` to
`reactifact.knowledge.query(...)`.

`min_score` filters dense cosine results only. Hybrid scores are rank-fusion
scores, not similarities, so `min_score` with `hybrid=True` raises `ConfigError`
instead of silently dropping results. `hybrid=True` also requires an index with
`keyword_search`; dense-only indexes must use `hybrid=False`.

`max_per_document=N` keeps at most `N` chunks of the same document in the
result, so one long document cannot crowd out everything else. Documents are
identified by `document_id`/`documentId` metadata, falling back to
`source_uri`. The cap is applied before `rerank`, so the reranker sees a
diverse candidate set.

`mmr=MMR(lambda_=0.3)` re-ranks over-fetched candidates by relevance **and**
novelty (Maximal Marginal Relevance). `lambda_=1` is pure relevance, `0` is
pure novelty; the pipeline embeds candidate texts with its own embedder, after
`min_score`/`max_per_document` and before `rerank`. `query_by_vector` requires
`embedder=` when MMR is used.

Every hit carries retrieval provenance: `dense_rank`, `keyword_rank`,
`rerank_rank`, `score_kind` (`"dense"` or `"rrf"`) and a stable `chunk_id`.
`IndexSource` puts them under `SourceRef.metadata["retrieval"]` and uses the
chunk id as the ref `fragment`, so two chunks of one document get distinct
artifact ids.

Already have a vector? `query_by_vector(...)` runs the same retrieval without
embedding the text. Pass `query_text=` when using `hybrid=True` (BM25 needs
the words) or `rerank=` (the reranker needs the query).

## Retrieval metrics

`reactifact.eval.retrieval` scores ranking quality without an answer:
recall@k, precision@k, MRR, nDCG@k and hit rate. `reactifact.knowledge.eval`
wires a pipeline to those metrics:

```python
from reactifact.eval import RetrievalCase
from reactifact.knowledge import evaluate_pipeline

report = await evaluate_pipeline(
    pipeline,
    [
        RetrievalCase("how do I install?", relevant=["install.md"]),
        RetrievalCase("refund policy", relevant={"refund.md": 2.0}),
    ],
    k=5,
    hybrid=True,
)
print(report.render())
report.assert_passed({"recall": 0.9})   # CI gate
```

`relevant` is a list (binary) or a mapping (graded gains). The default key
compares documents (`documentId`, falling back to `source_uri`); pass
`key=chunk_key` for chunk-level metrics. `cases_from_dataset(dataset)` builds
cases from `inputs["query"]` and `reference_outputs["relevant"]`. A case
without relevant ids is skipped, never scored as zero.

## Rerank

The base hook is domain code: relevance policy is yours. `query` exposes it,
and an optional LLM-backed helper is available below:

```python
from collections.abc import Sequence
from reactifact.knowledge import SearchHit

def prefer_runbooks(
    query: str, hits: Sequence[SearchHit], top_k: int
) -> list[SearchHit]:
    ranked = sorted(
        hits,
        key=lambda hit: hit.metadata.get("kind") != "runbook",
    )
    return [hit.model_copy(update={"score": 1.0 - i / len(ranked)})
            for i, hit in enumerate(ranked[:top_k])]

hits = await pipeline.query(
    "checkout is timing out",
    top_k=5,
    hybrid=True,
    rerank=prefer_runbooks,
)
```

- Called after dense/hybrid retrieval and `min_score`, before the final
  `top_k` cut.
- Receives over-fetched candidates (`top_k * 4`), so it has room to promote or
  filter.
- May be synchronous or asynchronous; return any subset in any order.
- Exceptions propagate. This is application code, and silently falling back to
  the original order would hide relevance bugs. For best-effort retrieval,
  wrap it:

```python
async def safe_rerank(query, hits, top_k):
    try:
        return await my_reranker(query, hits, top_k)
    except Exception:
        logger.warning("domain rerank failed", exc_info=True)
        return list(hits[:top_k])
```

### Ready-made LLM reranker

`llm_reranker` is an opt-in factory, not a separate client: it uses the core
chat `LLMProvider`, which is independent of the embedding provider used to
build the index.

```python
from reactifact.knowledge import llm_reranker

rerank = llm_reranker(
    resources.llm,  # chat provider, not resources.embedder
    instructions="Prefer runbooks; ignore deprecated docs.",
)
hits = await pipeline.query("checkout is timing out", top_k=5, rerank=rerank)
```

A domain prompt can replace both levels:

```python
from reactifact.knowledge import RERANK_OUTPUT_CONTRACT, llm_reranker

def render(query, hits, top_k):
    lines = [f"Query: {query}"]
    for index, hit in enumerate(hits, start=1):
        kind = hit.metadata.get("kind", "doc")
        lines.append(f"[{index}] ({kind}) {hit.text[:800]}")
    return "\n".join(lines)

rerank = llm_reranker(
    resources.llm,
    system_prompt=(
        "You rank support excerpts. "
        + RERANK_OUTPUT_CONTRACT
        + " Prefer runbooks over marketing pages; prefer newer docs on ties."
    ),
    user_prompt=render,
)
```

- `system_prompt` replaces the default system prompt — keep
  `RERANK_OUTPUT_CONTRACT` in it.
- `instructions` appends domain rules to the default prompt.
- `user_prompt` replaces the numbered-excerpt renderer and receives full
  `SearchHit` objects, so it can use metadata (`kind`, `documentId`, ...).
- Fails soft: a provider error, invalid JSON or a non-permutation response calls
  `on_error` (or logs a warning) and keeps the original order. The raw
  `rerank=` hook stays fail-loud.
- Hybrid retrieval first: an LLM rerank adds latency, cost and
  non-determinism.

## Indexes

| Index | Persistence | Notes |
| --- | --- | --- |
| `MemoryIndex` | process | tests, small prototypes; supports keyword search |
| `SqliteIndex` | one file | zero infrastructure, brute-force cosine; supports keyword search |
| `QdrantIndex` | remote | raw REST client (no SDK); collection created on demand; hybrid narrows server-side then BM25-ranks locally |
| `PgVectorIndex` | Postgres | `pg` extra; requires `CREATE EXTENSION vector`; cosine; server-side metadata/ACL filters and `tsvector` keyword search |
| `ChromaIndex` | local dir / remote client | optional `chromadb` extra; cosine distance; dense only (`hybrid=True` raises `ConfigError`); optional `dimensions=`; pass `client=` to reuse an existing Chroma client |

All backends implement deterministic point IDs, per-source `reconcile`,
metadata filters and optional ACL visibility. Point IDs include the chunker's
`chunk_index`, so identical bodies in two sections stay distinct. Switching backends does not change
the pipeline.

Built-in indexes validate vector dimensionality: `dimensions=` pins the
expected size up front, otherwise the first upsert does; a later vector of a
different size raises `ConfigError` before anything is written. A changed
embedding model therefore fails at the boundary instead of deep inside a
database client. `ChromaIndex` additionally relies on Chroma's own collection
check for existing data.

Optional capabilities are runtime-checkable protocols, not `getattr` probes:
`KeywordIndexer` (`keyword_search`), `BatchIndexer` (`upsert_batch`) and
`CountableIndex` (`count`). An adapter implements only what it supports; the
pipeline checks the protocol and uses the capability or raises a clear
`ConfigError`.

`PgVectorIndex` requires `pip install "reactifact[pg]"` and a database with the
pgvector extension. Pass `dsn=` or `dsn_env=`; `text_search_config` defaults to
`simple` (language-neutral) and can be `english` for stemming. Its table lives
in the `reactifact` PostgreSQL schema by default (`schema=` overrides,
`schema=None` keeps the legacy search_path placement). When
`dimensions=` is omitted, an existing table's `vector(n)` dimension is read
from the database schema, so reopening an app can query/reconcile without
re-specifying it; an upsert with a different dimension still fails with
`ConfigError` before writing. Database operations on one `PgVectorIndex`
instance are serialized through its connection lock. `ChromaIndex` is optional:
`pip install "reactifact[knowledge-chroma]"`. Metadata values are stringified
for Chroma's scalar-only metadata; the full original metadata is preserved
under `__metadata` and returned in `SearchHit.metadata`.

## Incremental ingestion

`run(incremental=True)` keeps `DocStore` state keyed by **source identity and
a pipeline signature** (extraction, chunking, embedding settings). Changing
chunk size or the embedding model invalidates fingerprints instead of leaving
stale chunks. The document hash covers content type and metadata as well as
bytes, so an ACL/title/tag change re-indexes even when the text is unchanged.
State is committed only after a successful run. Runs are serialized per
`(state_path, source_id)` within the process; across processes the contract is
one ingestion writer per source (use an external lock if you fan out).

A connector failure aborts **before** reconciliation, so a transient outage
never makes the corpus look deleted.

### Capture receipts for ingestion

Pass `capture=True` (or `capture_store=...`, which implies it) to
`KnowledgePipeline` to pin the extraction step on every changed document:

```python
from reactifact.capture import FileCaptureStore
from reactifact.knowledge import KnowledgePipeline

pipeline = KnowledgePipeline(
    connector,
    embedder=embedder,
    index=index,
    archive=archive,
    capture=True,
    capture_store=FileCaptureStore(".reactifact/knowledge/captures"),
)
```

Each `Document.metadata["capture"]` then carries a `SourceCapture` with the raw
`RawDocument` SHA-256/size, content type, source fingerprint/revision, extractor
identity/config hash and `raw_archived` flag; the archive, chunks and
`IndexSource` refs propagate it. Failed extraction with
`on_error="collect"` records the failed capture on
`IngestFailure.capture` instead of hiding the attempt. Read it back with
`capture_from_metadata(document.metadata)`. This pins reproducibility and drift
of extraction; it does not certify that the source interpretation is correct.

### DocStore backends

`DocStore` is a protocol. `JsonDocStore` (the default behind `state_path=`) is
one JSON file rewritten on save — fine for small corpora. `SqliteDocStore`
keeps the same fingerprints and run ledger in SQLite with transactional
per-row writes:

```python
from reactifact.knowledge import SqliteDocStore

docstore = SqliteDocStore(".reactifact/knowledge/state.sqlite3")
await pipeline.run(docstore=docstore)
```

Both expose `entry`/`commit`/`save`/`record_run`/`runs`/`snapshot`, so the
pipeline and the status router do not care which backend is used. Pass
`docstore=` explicitly to choose SQLite; `state_path=` keeps using JSON.

### Failure isolation, progress and concurrency

By default a bad document aborts the run (`on_error="fail_fast"`). For large
corpora, collect failures and keep going:

```python
from reactifact.knowledge import IngestProgress

events: list[IngestProgress] = []
report = await pipeline.run(
    incremental=True,
    on_error="collect",
    on_progress=events.append,
)
report.documents_failed       # count
report.failures               # [IngestFailure(uri, stage, error), ...]
```

A failed document is **not committed** to `DocStore`; its previous index points
are kept and the next incremental run retries it. `on_progress` receives stage
events (`start`, `fetch`, `extract`, `embed`, `index`, `reconcile`, `done`) plus
per-document/failed events with counts.

`document_concurrency` (default `1`) parallelizes extract/chunk across
documents; progress events arrive as each document finishes. Connector fetching
remains owned by the connector; `ProviderEmbedder` already batches/concurrently
embeds.

`run(..., batch_size=N)` bounds ingestion memory: with a `ListingConnector`
only one batch of bodies is fetched, extracted, embedded and upserted at a
time, and per-batch pending chunks/vectors are released. State is still
committed once at the end; a fail-fast error leaves earlier batches indexed but
unreconciled, so the next run repairs them.

Without a `DocStore` (non-incremental runs) a failed document has no previous
hash to restore, so `on_error="collect"` skips deletion reconciliation for that
run: successful documents are still upserted, but nothing is deleted. Use
`incremental=True` for the full keep-and-retry behavior.

### Batch status and `ingest_all`

`IngestReport.status` is `ok`, `partial` or `failed`; `error` carries a fatal
run error when a batch orchestrator produced the report. `pipeline.run()` still
raises on a fatal error — use `ingest_all` to run several sources without
wrapping each one in `try/except`:

```python
from reactifact.knowledge import IngestJob, ingest_all

reports = await ingest_all(
    [
        IngestJob(pipeline_a, {"state_path": ".reactifact/a.json"}),
        IngestJob(pipeline_b, {"docstore": store_b}),
    ],
    max_concurrency=1,
)
for report in reports:
    print(report.source_id, report.status, report.error)
```

Results keep the input order. A failed pipeline becomes
`IngestReport(status="failed", error="Type: message", …)` with a `run`-stage
failure, while the other sources still run. `ingest_all_sync` is the
synchronous wrapper; `max_concurrency=1` is the safe default because indexes
and state files usually expect one writer per source. Pass `close=True` when
this call owns the pipelines: each one is closed in the same loop after its
run (including on failure).

## Bridge to the agent runtime

The two integrations are explicit and optional:

```python
from reactifact.knowledge import IndexSource, IngestStep

# retrieval as a regular reactifact Source
source = IndexSource(pipeline, hybrid=True)
ctx = Context(resources=RuntimeResources(embedder=..., sources={"kb": source}))

# ingestion as a typed Flow node (returns an IngestReportArtifact)
ingest = flow.node(IngestStep(pipeline), name="ingest")
```

For most services ingestion is a background job, not an agent step: call
`pipeline.run(...)` directly from the scheduler/worker and only expose
`IndexSource` to agents.

`IndexSource(expand="section")` (or `"document"`) makes `resolve` return the
parent section/document instead of the matched chunk: it re-fetches the source
document and runs the same extractor, so parent text is never stored in the
index. Expansion uses per-URI `fetch(uris=...)` for `ListingConnector`s and a
full fetch for plain connectors; a missing document or section raises
`KnowledgeError`, which `add_materialize_doc` reports through `on_error`.

`IndexSource(principals=["alice"])` (or a callable returning principals)
applies ACL filtering to every search, so RAG cannot silently query without an
identity. `require_principals=True` turns a missing identity into a
`ConfigError` instead of an unfiltered search.

## Full-text archive and query-only sources

`DocStore` stores fingerprints, not text. `IndexSource` with
`expand="section"|"document"` normally re-fetches the document from the
connector and re-runs the extractor. For API sources (Confluence cards, plugin
cards) or slow/offline sources, keep the extracted Canonical Content Tree in an
optional archive:

```python
from reactifact.knowledge import (
    IndexSource, KnowledgePipeline, SqliteDocumentArchive,
)

archive = SqliteDocumentArchive("var/knowledge/documents.sqlite3")
pipeline = KnowledgePipeline(connector, embedder=embedder, index=index, archive=archive)
source = IndexSource(pipeline, expand="document", archive=archive)
```

The pipeline writes each successfully extracted document to the archive and
reconciles removed URIs after a successful run, using the same
keep-on-failure rules as the index. `PostgresDocumentArchive(dsn)` uses the
``pg`` extra for a worker fleet and the `reactifact` schema by default
(`schema=` overrides, `schema=None` keeps legacy search_path tables); implement
the `DocumentArchive` protocol for another backend. Existing 0.38
SQLite/Postgres archives are migrated in place with a `metadata` column (old
rows read as `{}`).

`Document.metadata` carries the connector's source details (`sourceUrl`, path,
project, page id, update time, …). Extractors copy it from
`RawDocument.metadata`; the archive stores it, and
`IndexSource.resolve_document(ref)` returns the whole `Document` (text plus
metadata). With `expand="section"|"document"`, `asearch` also preloads the
archived metadata into `SourceRef.metadata`, so `sourceUrl`/`path` are available
without a second call (when an archive is configured). The built-in
`archive.get_text(uri)` and `reactifact.knowledge.document_text(document)`
give a flat text body for a citation store.

A query-only process can skip the connector entirely:

```python
source = IndexSource.from_index(
    index, embedder,
    archive=archive,
    scope_source_id="docs",   # omit to query every source in the index
    expand="document",
)
```

`IndexSource.from_index` searches the index and resolves sections/documents
from the archive; `scope_source_id` targets one indexed source, while the
default searches all. The archive stores text and metadata; ACL filters still
run in `query()` before a ref is returned, so do not use the archive as a back
door to documents the caller may not see.

## Custom connectors and indexes

The built-in `FilesystemConnector` covers the common local-docs case:

```python
from reactifact.knowledge import FilesystemConnector, KnowledgePipeline

pipeline = KnowledgePipeline(
    FilesystemConnector("docs", source_id="docs"),
    embedder=embedder,
    index=index,
)
```

It provides content fingerprints and `fetch(uris=...)`, so incremental runs
skip unchanged files. A missing root raises `SourceError` instead of treating
the corpus as empty and reconciling it away.

### Built-in connectors and extractors

| Connector | Notes |
| --- | --- |
| `FilesystemConnector` | text files under a directory; content hashes; per-URI fetch |
| `HttpConnector` | explicit URLs or a sitemap; `ETag`/`Last-Modified` fingerprints; `httpx` is a core dependency |
| `S3Connector` | one bucket with an optional prefix; `ETag` listing; `knowledge-s3` (`boto3`) |
| `GcsConnector` | one bucket; generation/ETag listing; `knowledge-gcs` (`google-cloud-storage`) |
| `AzureBlobConnector` | one container; ETag listing; `knowledge-azure` (`azure-storage-blob`) |
| `GitLabConnector` | one project or a whole group; globs/exclude globs; blob-SHA listing; raw fetch; no local mirror; optional `include_last_commit` (`httpx`) |
| `ConfluenceConnector` | spaces and/or page ids; version fingerprints; `allowed_spaces` allowlist; `include_children="auto"`; card/full page mode (`httpx`) |
| `InMemoryConnector` | a `{uri: text}` mapping for tests, profiles and static docs |

| Extractor | Input | Extra |
| --- | --- | --- |
| `MarkdownExtractor` | Markdown / plain text | — |
| `HtmlExtractor` | static HTML | — |
| `CsvExtractor` | CSV → Markdown table sections | — |
| `JsonExtractor` | JSON objects/arrays → sections | — |
| `PdfExtractor` | one section per PDF page | `knowledge-pdf` (`pypdf`) |
| `DocxExtractor` | DOCX headings, paragraphs, tables | `knowledge-office` (`python-docx`) |
| `XlsxExtractor` | one section per sheet, rows as `a | b | c` | `knowledge-office` (`openpyxl`) |
| `PptxExtractor` | one section per slide: title, text, tables | `knowledge-office` (`python-pptx`) |
| `XmlExtractor` | path-addressed leaves (`root/item/name: …`) | `knowledge-xml` (`defusedxml`) |

`AutoExtractor` dispatches by content type, then by URI suffix. Optional
extractors are imported lazily and the error names the extra to install.

```python
from reactifact.knowledge import HttpConnector

pipeline = KnowledgePipeline(
    HttpConnector(sitemap="https://docs.example/sitemap.xml"),
    embedder=embedder,
    index=index,
)
```

There is no registry to extend — implement the protocol and pass an instance:

- **Source connectors** satisfy `Connector` (`source_id` + `fetch()`), or
  `ListingConnector` (adds `list_documents()` and `fetch(uris=...)` for cheap
  incremental skips).
- **Vector stores** satisfy `Indexer` (`upsert`, `reconcile`, `search`); add
  `KeywordIndexer.keyword_search` for hybrid retrieval,
  `BatchIndexer.upsert_batch` for bulk writes and `CountableIndex.count` for
  the status page. These are runtime-checkable protocols: implementing the
  method is the whole registration step.

`MemoryIndex`, `SqliteIndex`, `QdrantIndex`, `PgVectorIndex` and `ChromaIndex`
are reference implementations of the same contract; a Milvus adapter is just
another class passed as `index=`.

### Writing your own index

A store needs only `upsert`, `reconcile`, `search` (and `aclose`); this minimal
adapter shows the required semantics:

```python
from collections.abc import Mapping, Sequence

from reactifact.knowledge import Chunk, SearchHit
from reactifact.knowledge.indexes import check_dimensions, point_id


class MyIndex:
    def __init__(self) -> None:
        self._rows = {}
        self._dimensions = None

    async def upsert(self, chunk, vector, *, source_id, artifact_hash):
        self._dimensions = check_dimensions(
            self._dimensions, vector, backend="myindex"
        )
        pid = str(
            point_id(
                chunk.source_uri,
                chunk.text,
                chunk_index=chunk.metadata.get("chunk_index"),
            )
        )
        self._rows[pid] = (chunk, vector, source_id, artifact_hash)

    async def reconcile(self, source_id: str, current: Mapping[str, str]) -> None:
        for pid, (chunk, _vector, source, artifact_hash) in list(self._rows.items()):
            if source == source_id and current.get(chunk.source_uri) != artifact_hash:
                del self._rows[pid]

    async def search(
        self,
        vector: list[float],
        *,
        top_k: int = 5,
        filters: Mapping[str, str] | None = None,
        principals: Sequence[str] | None = None,
        source_id: str | None = None,
    ) -> list[SearchHit]:
        check_dimensions(self._dimensions, vector, backend="myindex")
        hits = []
        for chunk, stored, source, _artifact_hash in self._rows.values():
            if source_id is not None and source != source_id:
                continue
            if filters and not all(
                str(chunk.metadata.get(key)) == value
                for key, value in filters.items()
            ):
                continue
            acl = chunk.metadata.get("acl")
            if (
                principals is not None
                and isinstance(acl, (list, tuple))
                and acl
                and not (set(map(str, acl)) & set(map(str, principals)))
            ):
                continue
            hits.append(
                SearchHit(
                    text=chunk.text,
                    source_uri=chunk.source_uri,
                    metadata=dict(chunk.metadata),
                    score=sum(a * b for a, b in zip(vector, stored)),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    async def aclose(self) -> None:
        pass
```

Key behaviours the pipeline relies on: deterministic ids (`point_id` or
`chunk_point_id` so re-ingesting replaces a point), `source_id` and metadata
filters, ACL filtering when `principals` is supplied, per-source `reconcile`,
`ConfigError` on dimension mismatch, and idempotent `aclose()`. Add
`upsert_batch`, `keyword_search` and `count` to opt into `BatchIndexer`,
`KeywordIndexer` (hybrid retrieval) and `CountableIndex` (status page).

Run the same contract suite as the built-in indexes:

```python
import asyncio

from reactifact.knowledge import assert_index_contract


def test_my_index_contract() -> None:
    asyncio.run(
        assert_index_contract(
            MyIndex(),
            keyword_search=False,  # set True when keyword_search() is implemented
            batch=False,           # set True when upsert_batch() is implemented
        )
    )
```

`assert_index_contract` checks deterministic ids, metadata/ACL/`source_id`
filters, reconciliation, dimension-mismatch and empty-vector errors, optional
capabilities and `aclose()`. Use a fresh index (or matching 2-d vectors) for the
contract run; it writes and reconciles uniquely tagged chunks.

## CLI, scheduling and the job ledger

`reactifact knowledge sync` runs the registered sources once and exits — the
primitive cron, a Kubernetes CronJob, and Celery/Dramatiq all call:

```bash
reactifact knowledge sync myapp.knowledge:REGISTRY --all --incremental \
  --state .reactifact/knowledge/state.sqlite3 \
  --jobs-db .reactifact/knowledge/jobs.sqlite3 --json
```

The registry is a `{source_id: factory}` dict or any object with
`build(source_id)`. Pipelines are built inside the runner, so their clients bind
to the runner's loop and close there.

Every run is claimed in a **job ledger** before it starts. The ledger is SQLite
by default (`.reactifact/knowledge/jobs.sqlite3`) and Postgres with
`--dsn`/`REACTIFACT_KNOWLEDGE_JOBS_DSN` (the ``pg`` extra). A partial unique
index over `(source_id) WHERE status IN ('queued','running')` makes a second
enqueue return the active job instead of starting a duplicate;
`run_specs_sync` reports that as `IngestStatus.SKIPPED`.

```bash
reactifact knowledge jobs --source confluence --status failed --limit 20
```

Environment (flags win): `REACTIFACT_KNOWLEDGE_REGISTRY`, `_SOURCES`, `_STATE`,
`_JOBS_DB`, `_JOBS_DSN`, `_CRON`, `_TZ`, `_INCREMENTAL`, `_JSON`.

`--cron "*/15 * * * *" --tz Europe/Moscow` turns the command into a
single-process scheduler (`knowledge-scheduler` extra, `croniter`). It is
deliberately not HA: use a Kubernetes CronJob with
`concurrencyPolicy: Forbid`, or Celery beat, for a fleet. The ledger still
prevents two workers from running one source at the same time.

For Celery/Dramatiq, call the runner directly:

```python
from reactifact.knowledge import IngestSpec, PostgresJobLedger, run_specs_sync

reports = run_specs_sync(
    [IngestSpec("confluence")],
    registry,
    ledger=PostgresJobLedger(dsn),
    worker="celery@ingest-1",
)
```

`failure_kind(exc)` classifies `SourceError`, timeouts and connection errors as
`TRANSIENT` and everything else as `PERMANENT`, so a queue retries only what can
succeed. `PostgresJobLedger` and `PostgresDocumentArchive` use the `reactifact`
PostgreSQL schema by default; pass `schema=` for another namespace or
`schema=None` for legacy search_path tables.

## Offload policy

Parsing is CPU-bound and the sync clients block; neither may run on the caller's
event loop. `OffloadPolicy` names where each kind runs:

```python
from reactifact.knowledge import OffloadMode, OffloadPolicy

pipeline = KnowledgePipeline(
    connector,
    embedder=embedder,
    offload=OffloadPolicy(
        io=OffloadMode.THREAD,       # S3/GCS/Azure, docstore writes
        parsers=OffloadMode.THREAD,  # PDF/DOCX/XLSX/PPTX/XML (default)
    ),
)
```

- `INLINE` — the caller already isolated the work (Celery prefork, CLI);
- `THREAD` — default; the loop stays responsive (the GIL is still shared);
- `PROCESS` — true parallelism for parsers; requires picklable extractors.

Built-in extractors are `OffloadedExtractor`s: `extract_sync` runs through the
policy, while the async `extract` API is unchanged. Custom async extractors run
inline; wrap them or submit them to your own executor.

## Status page (optional FastAPI router)

Ingestion is a background job, not an agent run, so it does not go into
`RunTrace`. The knowledge layer ships a separate read-only router that reads the
`DocStore` run history and, when configured, the job ledger:

```python
from fastapi import FastAPI
from reactifact.knowledge.web import create_knowledge_router

app = FastAPI()
app.include_router(
    create_knowledge_router(docstore, index=pipeline.index, ledger=ledger),
    prefix="/knowledge",
)
```

- `GET /knowledge/` — jobs (status, attempt, duration, docs/chunks, error,
  cancel) and per-source run history.
- `GET /knowledge/api/knowledge/status` — per-source data as JSON.
- `GET /knowledge/api/knowledge/jobs` — `?source=&status=&limit=`.
- `GET /knowledge/api/knowledge/jobs/{id}` — one job with its report.
- `POST /knowledge/api/knowledge/jobs/{id}/cancel` — request cancellation; the
  runner polls the ledger and stops between documents.
- `index` is optional; when given, the page also shows the backend type and
  `count()`. `ledger` is optional; without it the page shows run history only.

With the pipeline app, mount it in one line:

```python
app = application.http(knowledge=(docstore, pipeline.index, ledger))
```

It requires the `web` extra (`pip install "reactifact[web]"`) and is mounted
independently from the traces router. The traces dashboard keeps describing
agent runs; `/knowledge` describes corpus builds.

## Putting it in an app

A knowledge assistant is two concerns even when it runs in one process:

- **ingest** — a CLI/cron/worker run that writes the index and state;
- **serve** — the FastAPI/agent process that queries the index and shows
  `/knowledge`.

Wire them once in the composition root (or app lifespan), not per request:

```python
from reactifact import RuntimeResources
from reactifact.knowledge import IndexSource, SqliteDocStore, SqliteJobLedger

docstore = SqliteDocStore("var/knowledge/state.sqlite3")
pipeline = build_pipeline()          # connector + embedder + index
ledger = SqliteJobLedger("var/knowledge/jobs.sqlite3")
kb = IndexSource(pipeline, hybrid=True)
resources = RuntimeResources(sources={"kb": kb})

# Application: one line for the jobs page
http = application.http(knowledge=(docstore, pipeline.index, ledger))
```

```python
# Ingest worker: cron, Kubernetes CronJob, Celery or Dramatiq.
from reactifact.knowledge import (
    DictRegistry, IngestSpec, SqliteJobLedger, run_specs_sync,
)

ledger = SqliteJobLedger("var/knowledge/jobs.sqlite3")
reports = run_specs_sync(
    [IngestSpec("docs", incremental=True)],
    DictRegistry({"docs": build_pipeline}),
    ledger=ledger,
    worker="ingest-1",
)
```

`build_pipeline` must be a **factory** that builds a fresh pipeline (and its
clients) inside the worker's event loop; `run_specs_sync` owns and closes it.
The serve process keeps one pipeline only to expose `IndexSource` to agents —
do not pass that object across event loops or processes.

For a small single-process app, `KnowledgeRefresher` adds a single-flight
startup/interval loop without a broker. Run the sync runner in its own thread so
health checks stay responsive:

```python
import asyncio
from reactifact.knowledge import (
    DictRegistry, KnowledgeRefresher, run_specs_sync,
)

refresher = KnowledgeRefresher(
    lambda: asyncio.to_thread(
        run_specs_sync, specs, DictRegistry({"docs": build_pipeline}),
        ledger=ledger, worker="app-refresher",
    ),
    interval_seconds=600,
)
refresher.start()       # call inside the app lifespan
# await refresher.aclose() on shutdown
```

It is deliberately not HA: the ledger still prevents two processes from running
one source. Use the CLI/cron or a queue for a fleet.

Install only what you ingest: `knowledge` is the core layer; `knowledge-pdf`,
`knowledge-office` (DOCX/XLSX/PPTX), `knowledge-xml`, `knowledge-gcs` and
`knowledge-azure` add formats/stores; `web` adds the router. Keep state, index
and ledger in one shared location: the page reads the `DocStore` you pass it,
so use the same backend/path as the worker (`--state` is JSON by default; pass
`SqliteDocStore` explicitly for SQLite). For a fleet, move the ledger to
`PostgresJobLedger` and the index to Qdrant/PgVector.

A complete offline version is
[`examples/knowledge_formats`](https://github.com/bzdvdn/reactifact/tree/master/examples/knowledge_formats):
generated Markdown/CSV/XLSX/PPTX/XML, SQLite ledger, `knowledge sync|jobs` and
the `/knowledge` page.

## What is intentionally absent

- YAML pipelines and a broker/scheduler of its own (the CLI is one-shot or a
  single-process `--cron`; Celery/Dramatiq own the fleet).
- A plugin registry / type strings.
- Answer synthesis, reranking and chat — use `recipes.add_search_sources` +
  `recipes.add_materialize_doc` + `structured_llm`/`llm_reply`,
  `reactifact.providers` and `reactifact.recipes`.
- Evaluation and tracing — use `reactifact.eval` and `reactifact.tracing`.

Keeping those out of `knowledge` is what makes it a capability layer rather
than a second framework inside reactifact.
