# knowledge_formats — one corpus, five formats, one job ledger

A production-shaped ingestion demo for the 0.38 knowledge layer. One pipeline
reads Markdown, CSV, XLSX, PPTX and XML; the framework CLI and the FastAPI page
read the same SQLite job ledger. No API key and no network are required.

```text
LocalCorpusConnector ─┐
GcsConnector ─────────┼─> AutoExtractor ─> SectionsChunker ─> HashEmbedder ─> SqliteIndex
AzureBlobConnector ───┘        │                                    │
                               └────────────> JsonDocStore (incremental state)
                                                    │
                              run_specs_sync ─> SqliteJobLedger ─> /knowledge page
```

The corpus is generated on first run (no binary fixtures in git):

| File | Extractor | What the CCT contains |
| --- | --- | --- |
| `handbook.md` | `MarkdownExtractor` | one section per heading |
| `orders.csv` | `CsvExtractor` | a Markdown table section |
| `orders.xlsx` | `XlsxExtractor` | one section per sheet (`Orders`, `Notes`) |
| `deck.pptx` | `PptxExtractor` | one section per slide (title, body) |
| `catalog.xml` | `XmlExtractor` | path-addressed leaves (`catalog/item/name: …`) |

## Run

```bash
# demo: corpus -> run_specs_sync -> ledger -> hybrid query, all offline
.venv/bin/python -m examples.knowledge_formats

# the extracted Canonical Content Tree, format by format
.venv/bin/python -m examples.knowledge_formats extract

# ledger history (same rows the page renders)
.venv/bin/python -m examples.knowledge_formats jobs

# /knowledge jobs page + /api/query
.venv/bin/python -m examples.knowledge_formats serve
open http://127.0.0.1:8000/knowledge/
```

The default demo reruns incrementally: the second run reports
`changed=0 skipped=5`, while the ledger keeps both jobs. Delete
`.reactifact/knowledge_formats/state.json` (or pass `--dir`) to force a fresh
state; the index is `index.sqlite3` in the same directory.

## The framework CLI is the same runner

The demo calls `run_specs_sync` with a `DictRegistry`, an `IngestSpec` and a
`SqliteJobLedger` — exactly what `reactifact knowledge sync` does. The same
registry is importable as `examples.knowledge_formats.pipeline:REGISTRY`:

```bash
export KNOWLEDGE_FORMATS_DIR=.reactifact/knowledge_formats

.venv/bin/python -m reactifact knowledge sync \
  examples.knowledge_formats.pipeline:REGISTRY \
  --source corpus \
  --state .reactifact/knowledge_formats/state.json \
  --jobs-db .reactifact/knowledge_formats/jobs.sqlite3

.venv/bin/python -m reactifact knowledge jobs \
  --jobs-db .reactifact/knowledge_formats/jobs.sqlite3
```

`--cron "*/15 * * * *" --tz Europe/Moscow` turns `sync` into a one-process
scheduler (`knowledge-scheduler` extra). In a fleet, run the command from a
Kubernetes CronJob with `concurrencyPolicy: Forbid`, or call `run_specs_sync`
from Celery/Dramatiq; the ledger's partial unique index still prevents two
runs of `corpus` at the same time.

## GCS and Azure

The local connector exists because the built-in `FilesystemConnector` only
reads text. Object stores need no custom connector: they already return bytes
and a content type, so the pipeline is unchanged.

```bash
# GCS (knowledge-gcs extra, Application Default Credentials)
KNOWLEDGE_FORMATS_STORE=gcs \
KNOWLEDGE_FORMATS_BUCKET=my-corpus \
KNOWLEDGE_FORMATS_PREFIX=handbook/ \
  .venv/bin/python -m examples.knowledge_formats --store gcs

# Azure Blob (knowledge-azure extra, connection string or account URL)
KNOWLEDGE_FORMATS_STORE=azure \
KNOWLEDGE_FORMATS_CONTAINER=my-corpus \
KNOWLEDGE_FORMATS_AZURE_CONNECTION="$AZURE_STORAGE_CONNECTION_STRING" \
  .venv/bin/python -m examples.knowledge_formats --store azure
```

Both connectors list generation/ETag fingerprints, so incremental runs skip
unchanged objects without downloading them. Tests inject SDK-shaped fake
clients instead of credentials (see
`tests/test_knowledge_formats_example.py`), which keeps the connector wiring in
CI without a network.

## Jobs page

`examples/knowledge_formats/web.py` mounts the framework router at
`/knowledge`:

- `GET /knowledge/` — jobs table (status, attempt, duration, docs/chunks, error,
  cancel) and per-source run history;
- `GET /knowledge/api/knowledge/jobs?source=&status=&limit=`;
- `POST /knowledge/api/knowledge/jobs/{id}/cancel` — cooperative cancel: the
  runner stops between documents and marks the job `cancelled`.

The page and the CLI read the same `jobs.sqlite3`, so a cron run appears there
without extra wiring. `serve --no-ingest` serves an existing index; the demo's
own `GET /api/query?q=…&top_k=3` uses the persisted `SqliteIndex`.

## Offload

`build_pipeline` uses `OffloadPolicy(io=THREAD, parsers=THREAD)`: XLSX/PPTX/XML
parsing and SQLite writes stay off the event loop, which matters when the
pipeline runs inside FastAPI. A Celery prefork worker that already isolated the
job can pass `OffloadMode.INLINE` instead; `PROCESS` is opt-in because parser
instances must be picklable.

## Structure

```text
knowledge_formats/
├── corpus.py       # deterministic five-format corpus generator
├── connector.py    # LocalCorpusConnector (ListingConnector over bytes)
├── pipeline.py     # paths, build_pipeline, REGISTRY, run_ingest
├── main.py         # demo | extract | jobs | serve
├── web.py          # FastAPI + /knowledge router + /api/query
└── __main__.py     # python -m examples.knowledge_formats
```

## What to replace in production

- `HashEmbedder` → `ProviderEmbedder` over your embedding provider, with the
  same `dimensions=` on the index;
- `SqliteIndex` → `QdrantIndex` / `PgVectorIndex` / `ChromaIndex` for a fleet;
- `JsonDocStore` → `SqliteDocStore` for large corpora (the CLI's `--state` path
  is the same injection point);
- `SqliteJobLedger` → `PostgresJobLedger(dsn)` for a worker fleet;
- the generated corpus → your bucket/container, using the same selectors and
  `REGISTRY` shape.
