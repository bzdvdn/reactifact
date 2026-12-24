---
name: reactifact-knowledge
description: Ingest and query a maintained document corpus with reactifact.knowledge — connectors (Filesystem/HTTP/S3/GCS/Azure/GitLab/Confluence/InMemory), extractors (Markdown/HTML/CSV/JSON/PDF/DOCX/XLSX/PPTX/XML), chunking, embedders, indexes, incremental DocStore, full-text archive, ACL/hybrid retrieval, offload, the job ledger/CLI and `/knowledge` page. Use when the user must build or refresh a knowledge base, index files/spreadsheets/PDFs/a wiki, choose a connector or vector store, run or schedule ingestion, or resolve citations from an archive. Not for query-time source fan-out and RAG recipes (reactifact-rag), prompt/tool-loop design (reactifact-llm), or quality metrics alone (reactifact-eval).
---

# Knowledge ingestion and retrieval

`reactifact.knowledge` is the optional corpus layer. It owns the fixed linear
pipeline and leaves agent orchestration to reactifact:

```text
Connector -> RawDocument -> Document (CCT) -> Chunk -> Embedder -> Index
                              |
                              +-> DocStore fingerprints (incremental)
                              +-> DocumentArchive (full text, optional)
```

It is code-first: a connector is an object, configuration is ordinary Python,
and there is no YAML loader or plugin registry. The package is imported lazily
and adds no runtime dependencies.

For query-time `Source` fan-out, `add_materialize_doc`, citations and RAG recipes,
use `reactifact-rag` instead. This skill owns ingestion, indexes and ops.

## Canonical pipeline

```python
import asyncio
from reactifact.eval import RetrievalCase
from reactifact.knowledge import (
    HashEmbedder, KnowledgePipeline, MemoryIndex, RawDocument,
    evaluate_pipeline,
)

class DictConnector:
    source_id = "docs"
    def __init__(self, docs):
        self.docs = docs
    async def fetch(self):
        return [
            RawDocument.from_text(step_id=uri, uri=uri, text=text, title=uri)
            for uri, text in self.docs.items()
        ]

pipeline = KnowledgePipeline(
    DictConnector({
        "guide.md": "# Install\n\nRun pip install reactifact.\n\n"
                    "# Refunds\n\nRefunds within 30 days.",
    }),
    embedder=HashEmbedder(dimensions=64),
    index=MemoryIndex(),
)
report = asyncio.run(pipeline.run())
hits = asyncio.run(pipeline.query("refund", top_k=2, hybrid=True))
assert report.chunks_indexed > 0
assert hits and hits[0].chunk_id
assert all(hit.score_kind == "rrf" for hit in hits)

metrics = asyncio.run(
    evaluate_pipeline(
        pipeline,
        [RetrievalCase("refund", ["guide.md"])],
        k=1,
    )
)
assert metrics.aggregate()["mrr"] == 1.0
```

A real app usually uses `SectionsChunker(max_tokens=400, overlap=60)` and a
provider embedder instead of the toy classes above.

## Connectors and extractors

| Connector | Notes |
| --- | --- |
| `FilesystemConnector` | text files (`.md`/`.txt`); content hashes; per-URI fetch |
| `HttpConnector` | explicit URLs or a sitemap; `ETag`/`Last-Modified` |
| `S3Connector` | one bucket; `ETag`; `knowledge-s3` (`boto3`) |
| `GcsConnector` | one bucket; generation/ETag; `knowledge-gcs` |
| `AzureBlobConnector` | one container; `ETag`; `knowledge-azure` |
| `GitLabConnector` | one project or a group; `globs`/`exclude_globs`; project include/exclude; blob-SHA listing; raw fetch; no mirror; optional `include_last_commit` |
| `ConfluenceConnector` | spaces/page ids; version fingerprints; `allowed_spaces` allowlist; `include_children="auto"`; card/full |
| `InMemoryConnector` | `{uri: text}` mapping for tests, profiles, static docs |

`AutoExtractor` dispatches by content type, then URI suffix:

| Input | Extra |
| --- | --- |
| Markdown / HTML / CSV / JSON | core |
| PDF | `knowledge-pdf` (`pypdf`) |
| DOCX / XLSX / PPTX | `knowledge-office` (`python-docx`, `openpyxl`, `python-pptx`) |
| XML | `knowledge-xml` (`defusedxml`) |

`FilesystemConnector` is text-only. For a mixed folder, implement
`Connector`/`ListingConnector` and return `RawDocument` **bytes** with the right
`content_type`; `examples/knowledge_formats` has a compact reference. Legacy
`.doc/.xls/.ppt` are intentionally unsupported — convert them or write a custom
`Extractor`.

A connector should raise `SourceError` on a provider failure. The pipeline
aborts **before** reconciliation, so a partial listing never looks like a
deleted corpus. `list_documents()` + `fetch(uris=...)` enable cheap incremental
runs; `fetch()` alone is the simpler shape.

## Incremental state, batching and offload

`run(incremental=True, state_path=...)` stores fingerprints in `DocStore`
(`JsonDocStore` by default, `SqliteDocStore` for scale). State is keyed by
source identity and a pipeline signature: changing the chunker, embedder or ACL
invalidates fingerprints instead of serving stale chunks.

- `run(batch_size=N)` bounds memory; with a `ListingConnector` it fetches one
  batch of bodies at a time.
- `on_error="collect"` isolates bad documents; `report.failures` names the URI,
  stage and error. A failed document keeps its previous points and is retried.
- `on_progress` receives `IngestProgress` (`start`, `fetch`, `extract`, `embed`,
  `index`, `reconcile`, `done`, per-document and failed events).
- `document_concurrency=N` parallelizes extract/chunk across documents.
- `KnowledgePipeline(..., capture=True, capture_store=FileCaptureStore(...))`
  attaches a `SourceCapture` to `Document.metadata["capture"]` (raw digest,
  source revision, extractor identity/config; archive/chunks/refs propagate
  it) and records failed captures on `IngestFailure.capture`.
- `OffloadPolicy(io=THREAD, parsers=THREAD)` is the default: sync SDK calls and
  PDF/DOCX/XLSX/PPTX/XML parsing stay off the caller's event loop. Use `INLINE`
  in a Celery prefork worker that already isolated the job; `PROCESS` only for
  picklable parsers.

`ingest_all(jobs, max_concurrency=1)` runs several pipelines and turns a failure
into a failed report instead of aborting the batch. Pass `close=True` when the
call owns the pipelines; each is closed in the same loop after its run.

## Jobs, CLI and the operator page

For a worker/cron, ingestion is a background job, not an agent step.
`run_specs_sync` is the queue-agnostic entry point; the ledger claims the run and
prevents a duplicate of the same source:

```python
import tempfile
from pathlib import Path
from reactifact.knowledge import (
    DictRegistry, HashEmbedder, IngestSpec, KnowledgePipeline, MemoryIndex,
    RawDocument, SqliteJobLedger, run_specs_sync,
)

class Docs:
    source_id = "docs"
    async def fetch(self):
        return [RawDocument.from_text(step_id="a.md", uri="a.md", text="# A\n\nhello")]

def build_pipeline():
    return KnowledgePipeline(
        Docs(), embedder=HashEmbedder(dimensions=8), index=MemoryIndex()
    )

with tempfile.TemporaryDirectory() as tmp:
    reports = run_specs_sync(
        [IngestSpec("docs", incremental=False)],
        DictRegistry({"docs": build_pipeline}),
        ledger=SqliteJobLedger(Path(tmp) / "jobs.sqlite3"),
        worker="skill",
    )
assert reports[0].documents_ingested == 1
```

The CLI is the same runner:

```bash
reactifact knowledge sync myapp.knowledge:REGISTRY --source docs \
  --state var/knowledge/state.json --jobs-db var/knowledge/jobs.sqlite3
reactifact knowledge jobs --jobs-db var/knowledge/jobs.sqlite3
```

`--cron/--tz` is a single-process scheduler; a Kubernetes CronJob or
Celery/Dramatiq owns a fleet. The registry is a `{source_id: factory}` dict or
any object with `build(source_id)`; factories run inside the runner's loop.

Mount the operator page with the same stores:

```python
# not-run: illustrative
from fastapi import FastAPI
from reactifact.knowledge.web import create_knowledge_router

app = FastAPI()
app.include_router(
    create_knowledge_router(docstore, index=pipeline.index, ledger=ledger),
    prefix="/knowledge",
)
```

`application.http(knowledge=(docstore, pipeline.index, ledger))` is the same
mount in one line. Ingestion is not a `RunTrace`: the ledger and `/knowledge`
page are its observability surface (jobs, attempts, docs/chunks, cooperative
cancel).

For a single-process app, `KnowledgeRefresher(refresh, interval_seconds=...)`
adds one in-flight startup/interval loop; run `run_specs_sync` inside
`asyncio.to_thread` so health checks stay responsive. It is not HA; the ledger
still dedupes across processes.

## Archive and query-only sources

`DocStore` stores fingerprints, not text. For `expand="section"|"document"` over
API sources, or a separate query process, keep the extracted CCT in an archive:

```python
# not-run: illustrative — connector/embedder/index are app collaborators
from reactifact.knowledge import IndexSource, KnowledgePipeline, SqliteDocumentArchive

archive = SqliteDocumentArchive("var/knowledge/documents.sqlite3")
pipeline = KnowledgePipeline(connector, embedder=embedder, index=index, archive=archive)
source = IndexSource(pipeline, expand="document", archive=archive)

# query-only process: no connector, no fake pipeline
query_source = IndexSource.from_index(
    index, embedder, archive=archive, scope_source_id="docs", expand="document"
)
```

`PostgresDocumentArchive` and `PostgresJobLedger` default to the `reactifact`
PostgreSQL schema (`schema=` overrides, `schema=None` keeps legacy search_path
tables); `PgVectorIndex` tables also default to `reactifact`. `SqliteDocumentArchive`
is the zero-config backend; `PostgresDocumentArchive`
uses the `pg` extra. The pipeline writes changed documents and reconciles
removed URIs only after a successful run. `Document.metadata` (sourceUrl, path,
page id, update time) is stored with the text; `IndexSource.resolve_document`
returns it, and `asearch` with `expand="section"|"document"` preloads it into
`SourceRef.metadata`. ACL filtering still happens in `query()`; the archive is
not an authorization bypass.

## Indexes and retrieval

| Index | Persistence | Notes |
| --- | --- | --- |
| `MemoryIndex` | process | tests/prototypes; keyword search |
| `SqliteIndex` | one file | zero infrastructure; brute-force cosine; keyword |
| `QdrantIndex` | remote | raw REST; hybrid narrows server-side then BM25 locally |
| `PgVectorIndex` | Postgres | `pg`; pgvector; server-side filters and `tsvector` |
| `ChromaIndex` | local/remote | optional `chromadb`; dense only |

`query(text, ...)` supports `hybrid=True`, `filters`, `principals` (ACL),
`min_score`, `max_per_document`, `mmr=MMR(lambda_=0.3)` and `rerank`. Hits carry
`dense_rank`, `keyword_rank`, `rerank_rank`, `score_kind` and a stable
`chunk_id`. `query_by_vector` reuses a vector; `embedder=` is required for MMR.

`IndexSource(pipeline, expand="section", principals=["alice"],
require_principals=True)` exposes the index as a regular `Source` for
`add_search_sources` / `add_materialize_doc`; `principals` filters every search and
`require_principals` rejects a missing identity. `expand` returns the matched
chunk, parent section or whole document. Use `reactifact-rag` for the full
retrieval/citation pattern.

`reactifact.eval` ships retrieval metrics (recall, precision, MRR, nDCG, hit
rate); `reactifact.knowledge.eval` adds `cases_from_dataset` for dataset-driven
retrieval evals.

## Where to look

- `docs/en/knowledge.md` — narrative guide, CLI/ledger, archive, app wiring.
- `docs/en/sources.md`, `docs/en/recipes.md` — query-time sources and RAG shapes
  (the `reactifact-rag` skill).
- Examples: `examples/knowledge_formats` (XLSX/PPTX/XML, GCS/Azure, ledger,
  `/knowledge`), `examples/knowledge` (multi-source chat and evidence).
