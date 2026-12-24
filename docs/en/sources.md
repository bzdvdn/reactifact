# Sources

The full source and `SourceRef` reference is [rendered from docstrings](../reference/sources.md).

A **Source** is a retrieval capability. Vector search is one strategy, not
*the* strategy — the filesystem, CSV, and the web (`WebSource`) are equally
first-class today, and **embeddings are optional**. The `Source` protocol
(`reactifact/sources.py`) is intentionally small so this list grows by adding
implementations, not by changing the abstraction — direct API, keyword, and
SQL sources are on the roadmap, not yet shipped (see
[roadmap](../roadmap.md#next)); don't reach for them until they land. Sources
live in `Context.resources.sources`.

A `Source` answers *how to retrieve at query time*. To build and incrementally
update an index from documents, use [`reactifact.knowledge`](knowledge.md) and
its ingestion-time `Connector`; `IndexSource` bridges a knowledge index back
into a regular `Source`. That is also the built-in path for vector search:
there is no `EmbeddingSource` in the core anymore, only the optional
`KnowledgePipeline` + `IndexSource` (or your own `Source` subclass).

```python
from reactifact import Context, RuntimeResources
from reactifact.sources import CSVSource, FileSystemSource, WebSource

ctx = Context(
    resources=RuntimeResources(
        sources={
            "docs": FileSystemSource("./docs"),                 # keyword by default
            "catalog": CSVSource("data/"),                      # a directory of .csv files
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

## The three built-in sources

| Source | Purpose | Notes |
| --- | --- | --- |
| `FileSystemSource` | keyword search over local files | `scorer` optional; keyword overlap by default |
| `CSVSource` | query catalog/price rows, returns structured rows | deterministic, no embeddings |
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