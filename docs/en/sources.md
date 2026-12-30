# Sources

The full source and `SourceRef` reference is [rendered from docstrings](../reference/sources.md).

A **Source** is a retrieval capability. Vector search is one strategy, not
*the* strategy — the filesystem, CSV, JSON files, SQLite tables and the web
(`WebSource`) are equally first-class today, and **embeddings are optional**.
The `Source` protocol (`reactifact/sources.py`) is intentionally small so this
list grows by adding implementations, not by changing the abstraction. The
warehouse snapshot capture protocol (`WarehouseSource`/`TableSnapshot`, see
below) has live `SQLiteWarehouseSource`/`PostgresWarehouseSource` adapters for
SQL/table read auditing; it is a capture protocol, not a query-time `Source`.
Sources live in `Context.resources.sources`.

A `Source` answers *how to retrieve at query time*. To build and incrementally
update an index from documents, use [`reactifact.knowledge`](knowledge.md) and
its ingestion-time `Connector`; `IndexSource` bridges a knowledge index back
into a regular `Source`. That is also the built-in path for vector search:
there is no `EmbeddingSource` in the core anymore, only the optional
`KnowledgePipeline` + `IndexSource` (or your own `Source` subclass).

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import (
    CSVSource,
    FileSystemSource,
    JSONSource,
    SQLiteSource,
    WebSource,
)

ctx = Context(
    resources=RuntimeResources(
        sources={
            "docs": FileSystemSource("./docs"),                 # keyword by default
            "catalog": CSVSource("data/"),                      # a directory of .csv files
            "json": JSONSource("data/json/"),                   # parsed JSON files + raw bytes
            "ledger": SQLiteSource(                             # keyword over table rows
                "app.db",
                table="refunds",
                locator_column="id",
                text_columns=("title", "body"),
                title_column="title",
            ),
            "web": WebSource(["https://example.com/docs"]),     # pages are fetched lazily
        }
    )
)
```

## SourceRef

The shared result of *every* search is a `SourceRef` — a ranked, scoped pointer:

```python
class SourceRef(BaseModel):
    source_id: str         # which source produced it
    locator: str           # stable locator inside the source (path / URL / id)
    fragment: str = ""     # chunk/section inside the locator; part of stable_id
    metadata: dict         # owner_id scoping, structured flag, extra context
    score: float | None    # rank/hit score, if the source scores
    title: str             # optional display title
    excerpt: str           # small preview snippet
    query_id: str          # the query that found it
```

`SourceRef.stable_id()` hashes `source_id:locator` plus the optional `fragment`,
so several chunks of one document get distinct refs; it lets you build
deterministic artifact ids (`ref:{stable_id}:{owner_id}` in `add_search_sources`),
so repeated searches are
idempotent.

## Built-in sources

| Source | Purpose | Notes |
| --- | --- | --- |
| `FileSystemSource` | keyword search over local files | `scorer` optional; keyword overlap by default |
| `CSVSource` | query catalog/price rows, returns structured rows | deterministic, no embeddings |
| `JSONSource` | local `.json` files; returns parsed JSON | captures original raw bytes + `application/json` |
| `SQLiteSource` | keyword search over configured SQLite text columns | connection per operation; `resolve` returns a row dict; identifiers validated, `where` is trusted SQL |
| `WebSource` | live web: search + **lazy** page resolution | fetches the *promised* docs on demand |

## Lazy materialization

`WebSource` (and remote sources generally) return *references*, not content.
Resolving the actual document is explicit and lazy — the knowledge demo fetches
only the pages it decides it needs, then links the matched document to the ref:

```text
SourceRef --materialized_from--> TypedDoc
```

## Captured resolution (extraction receipts)

`Source.resolve_captured(ref) -> ResolvedSource` resolves content together with
the evidence needed for an auditable receipt: `raw` bytes, `content_type`,
`source_revision` (ETag/commit/version when available) and `complete`.
`FileSystemSource`, `CSVSource` and `WebSource` pin the real source bytes (and
for web, the ETag/Last-Modified revision). A custom `Source` that only
implements `resolve()` still works: the default `resolve_captured()` hashes a
canonical representation of the returned content and marks the capture
`partial` (`complete=False`). Override `resolve_captured()` for real raw bytes
and `capture_identity(ref)` for extractor id/version/config.

`add_materialize_doc(..., capture=True)` writes a `SourceCapture` artifact
(`capture:resolved:{ref_id}`) linked
`doc --extracted_from--> capture --materialized_from--> SourceRef`; a failed
resolution creates a `failed` capture with the error instead of hiding it.
`AuditReport.captures` and `report_to_markdown` surface the raw digest,
extractor identity and status; `verify_capture_bytes` checks archived/fetched
bytes against the pinned digest. This certifies the extraction step; it does
not claim the source itself is truthful.

The [`add_materialize_doc` recipe](recipes.md) encodes exactly this flow.

## Warehouse/table snapshot captures

SQL/warehouse reads pin a time-slice, not just an artifact version. Subclass
`WarehouseSource` and implement `read_table(...) -> TableRead`; `capture(...)`
produces a `TableSnapshot` and can archive result bytes in a `CaptureStore`:

```python
# not-run: illustrative
from reactifact.capture import (
    InMemoryCaptureStore,
    TableRead,
    WarehouseSource,
    verify_table_snapshot,
)

class SalesWarehouse(WarehouseSource):
    def read_table(self, *, table, query, params, partition=""):
        # query your warehouse; return rows/raw bytes + source identity
        return TableRead(
            rows=rows,
            snapshot_id="warehouse-snapshot-id",
            as_of="2026-12-26T00:00:00Z",
            environment={"engine": "postgres", "engine_version": "16.2"},
        )

snapshot = await SalesWarehouse("warehouse:sales", warehouse="analytics").capture(
    table="refunds",
    query="SELECT amount, currency FROM refunds WHERE day = :day",
    params={"day": "2026-12-26"},
    capture_store=InMemoryCaptureStore(),
)
check = verify_table_snapshot(
    snapshot,
    rows=restated_rows,
    snapshot_id=live_snapshot_id,
    as_of=live_as_of,
    environment=live_environment,
)
```

`SQLiteWarehouseSource` and `PostgresWarehouseSource` implement this protocol
out of the box: SQLite runs read-only file queries (and reports its engine
version); PostgreSQL sets the transaction read-only, uses named `%(name)s`
placeholders and records `txid_current_snapshot()`/`CURRENT_TIMESTAMP` as
temporal identity when available. SQLite has no source-authoritative snapshot
id, so archive result bytes (`capture_store=`) when a complete receipt is
needed.

`query_sha256` covers the canonical query, bound params and extraction
contract; `result_sha256` pins exact result bytes; `snapshot_id`/`as_of` are
temporal identity; environment metadata (engine/schema/column version,
collation/timezone/planner settings) is kept separate; `capture_sha256` binds
the identity tuple so corrected-then-reverted bytes at a different time do not
collapse. `verify_table_snapshot` checks semantics first, then content, then
temporal identity, then environment: verdicts are `match`, `drift`,
`unverifiable` (including partial captures with no snapshot id/archive),
`same_extraction_newer_engine` and `environment_drift`. Matching bytes with a
different snapshot id/as-of is `drift` with `content_matches=True` and
`temporal_matches=False`; it never reports clean. Direct DB/tool reads that
bypass capture stay partial and cannot claim snapshot pinning.

## Typical retrieval stages in a demo

```text
question port ──► add_search_sources ──► SourceRefs (ranked, scoped to owner)
                                   │
                                   ▼  (select relevant + lazy resolve for web)
                              TypedDoc / row payloads
                                   │
                                   ▼
                            Evidence (extracted, scored)
```

## Example: CSVSource for deterministic numbers

Catalog pricing never goes through an LLM. A CSV source returns exact rows; the
estimate stage in the `repair` demo multiplies quantities × unit prices from
the catalog, deterministically (§67):

```python
catalog = CSVSource("data/", source_id="catalog")
refs = await catalog.asearch("штукатурка", limit=20)
```

You can point a `CSVSource` at any structured table and search it by keyword to
get the rows you need for a calculation.