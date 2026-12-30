# Sources and retrieval reference

A `Source` is a query-time retrieval capability. Register sources on
`RuntimeResources(sources={"id": source})`; `source_id` must match the dict key
so a `SourceRef` can be resolved back to its source.

## Source interface

```python
# not-run: illustrative
from reactifact.sources import Source, SourceRef


class MemorySource(Source):
    def __init__(self, docs, source_id="memory"):
        super().__init__(source_id)
        self._docs = docs

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        ...  # sync lexical search

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        ...  # optional async search; defaults to search()

    async def resolve(self, ref: SourceRef):
        ...  # materialize one ref
```

Built-ins: `FileSystemSource`, `CSVSource`, `JSONSource`, `SQLiteSource`,
`WebSource`; the optional knowledge layer adds `IndexSource` over a
`KnowledgePipeline`. Warehouse/table audit capture has live
`SQLiteWarehouseSource`/`PostgresWarehouseSource` adapters (see
`reactifact-observability`), separate from query-time `Source`s.

`SourceRef` fields: `source_id`, `locator`, `fragment`, `metadata`, `score`,
`title`, `excerpt`, `query_id`. `stable_id()` hashes `source_id:locator` plus
optional `fragment`; `fragment` distinguishes chunks of one document.

## `search_sources` and `add_search_sources`

`search_sources` is the pure fan-out helper:

```python
# not-run: illustrative
from reactifact.recipes import search_sources

refs = await search_sources(
    context,
    query,
    owner_id="user-1",
    limit=5,
    query_id=None,                 # defaults to owner_id
    extra_metadata=None,
    on_start=lambda sid: ...,      # progress: source starting
    on_count=lambda sid, n: ...,   # progress: hits found
)
```

It polls every registered source in order, ranks by score, keeps the top
`limit`, and tags refs with `owner_id`/`query_id`.

`add_search_sources` mounts that search as a typed Flow node and creates each
ranked hit as an idempotent `SourceRef` artifact under
`id=f"ref:{stable_id}:{owner}"`:

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.recipes import add_search_sources

flow = Flow("search")
question = flow.input(Question)
refs = add_search_sources(
    flow,
    source=question,
    query=lambda artifact: artifact.data.text,
    owner_id=lambda artifact: artifact.id,
    limit=5,
    name="search",
)
```

`query`, `owner_id`, `query_id` and `extra_metadata` may be values or callables
receiving the source `Artifact`. `on_start`/`on_count` are optional progress
hooks.

## `add_materialize_doc`

Resolve `SourceRef` artifacts lazily into domain documents with provenance:

```python
# not-run: illustrative
from reactifact.recipes import add_materialize_doc

docs = add_materialize_doc(
    flow,
    source=refs,
    doc_type=TypedDoc,
    text_field="content",
    field_map={"path": "locator"},     # optional field remapping
    relation="materialized_from",      # default MATERIALIZED_FROM
    refresh=True,
    on_error=lambda ref, exc: ...,     # missing source/diagnostic
    name="resolve",
)
```

The short form fills `text_field` with resolved content and the remaining
fields from the ref (`locator`, `source_id`, `title`, `query_id`, `score`,
`metadata`). For custom construction pass
`doc_factory=lambda ctx, ref_artifact, content: MyDoc(...)`. The document id is
`resolved:{ref_id}`; an existing document is reused with `refresh=False`. A
missing/unreadable source returns `None` and calls `on_error(ref, exc)`, never
crashes.

## Knowledge-backed retrieval

Use `reactifact-knowledge` for a maintained corpus. `IndexSource` is a regular
`Source` and works with the same `add_search_sources` / `add_materialize_doc`
builders:

```python
# not-run: illustrative — index is built by the ingestion app
from reactifact import RuntimeResources
from reactifact.knowledge import IndexSource

source = IndexSource(
    pipeline,
    hybrid=True,
    principals=["alice"],
    require_principals=True,
    expand="section",
)
resources = RuntimeResources(sources={"kb": source})
```

`IndexSource` supports `expand="section"|"document"`, ACL `principals`,
`max_per_document`, `mmr`, `rerank` and `top_k`; `from_index(index, embedder,
archive=...)` supports query-only processes. Full ingestion/archive/jobs docs
live in `docs/en/knowledge.md` and the `reactifact-knowledge` skill.
