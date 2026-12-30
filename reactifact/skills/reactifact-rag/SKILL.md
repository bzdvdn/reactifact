---
name: reactifact-rag
description: Retrieve external content in reactifact — configure Sources (filesystem, CSV, web), fan out with add_search_sources, materialize documents with provenance, resolve citations, and compose RAG, routing, plan-execute and reflection recipes. Use whenever a reactifact pipeline must search files/documents/the web, do retrieval-augmented generation, resolve citations, or when the user mentions sources, retrieval, RAG, or a scout/resolver step. For corpus ingestion, connectors, indexes, jobs and archives use reactifact-knowledge. Not for prompt or tool-loop design (reactifact-llm).
---

# Retrieval and recipes in reactifact

Retrieval is a **source capability**, not agent logic. A `Source` knows how to
`search(query)` and `resolve(ref)`; an agent just consumes a question and asks
its sources. This keeps the search mechanics (keyword, vector, SQL, HTTP) out of
the pipeline and swappable per environment.

## Sources

Register sources on `RuntimeResources(sources={...})`; an agent retrieves via
`add_search_sources` and materializes via `add_materialize_doc`.

| Source | Search |
| --- | --- |
| `FileSystemSource(root, source_id=..., scorer=...)` | lexical over `.md`/`.txt` |
| `CSVSource(root, source_id=..., scorer=...)` | lexical over rows; `resolve` returns a row dict |
| `JSONSource(root, source_id=..., scorer=...)` | lexical over `.json` files; `resolve` returns parsed JSON, captures raw bytes |
| `SQLiteSource(db, table=..., text_columns=..., locator_column=...)` | keyword over SQLite text columns; `resolve` returns a row dict; identifiers validated, `where` is trusted SQL |
| `WebSource(urls=[...])` | fetch + keyword |

For a maintained corpus, the optional knowledge layer provides
`IndexSource` (a normal `Source` over a `KnowledgePipeline` index). Ingestion,
connectors, indexes, archives and jobs are documented in the
`reactifact-knowledge` skill; this skill consumes the result.

`SourceRef` (an artifact you can save and link) carries `source_id`, `locator`,
`fragment`, `score`, `title`, `excerpt`, `query_id`, `metadata`; `fragment`
distinguishes chunks of one document and participates in `stable_id()`.

## Fan out → materialize (the RAG shape)

```python
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources
from reactifact.recipes import add_materialize_doc, add_search_sources
from reactifact.sources import Source, SourceRef


class Question(BaseModel):
    text: str


class Note(BaseModel):
    text: str


class MemorySource(Source):
    """A tiny source: search over a list of docs, resolve by index."""

    def __init__(self, docs, source_id="memory"):
        super().__init__(source_id=source_id)
        self._docs = docs

    def search(self, query, limit=10):
        terms = query.lower().split()
        scored = [
            (i, doc, sum(term in doc.lower() for term in terms))
            for i, doc in enumerate(self._docs)
        ]
        hits = [(i, doc, score) for i, doc, score in scored if score]
        return [
            SourceRef(
                source_id=self.source_id,
                locator=str(i),
                title=doc,
                score=float(score),
            )
            for i, doc, score in hits[:limit]
        ]

    async def resolve(self, ref):
        return self._docs[int(ref.locator)]


flow = Flow("scout")
question = flow.input(Question)
refs = add_search_sources(
    flow,
    source=question,
    owner_id="q1",
    name="scout",
)
notes = add_materialize_doc(
    flow,
    source=refs,
    doc_type=Note,
    doc_factory=lambda _ctx, ref, _content: Note(
        text=f"{ref.data.title} (score={ref.data.score})"
    ),
)
flow.output(notes)

ctx = Context(
    resources=RuntimeResources(
        sources={"memory": MemorySource(["gpu costs guide", "cpu notes"])}
    )
)
ctx.create(Question(text="gpu costs"))
flow.compile(validate=False).run_context(ctx)

assert ctx.list_artifacts(Note)              # ranked hits became artifacts
assert ctx.list_artifacts(SourceRef)         # the refs were created too
```

`add_search_sources` polls every configured source, ranks by score, and
creates **idempotent** `SourceRef` artifacts (`id=f"ref:{stable_id}:{owner}"`) — a repeated fan-out for the same owner is a create-or-refresh,
not a duplicate. `on_start`/`on_count` hooks let you announce progress.

To turn a ref into a real document with provenance, call `add_materialize_doc`.

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.recipes import add_materialize_doc


flow = Flow("answer")
ref = flow.input(SourceRef)
doc = add_materialize_doc(
    flow,
    source=ref,
    doc_type=Document,
    doc_factory=lambda ctx, source, content: Document(text=content),
    relation="materialized_from",
)
```

It creates the document with a stable id and links it `materialized_from →
SourceRef` (configurable relation). Pass `capture=True` to also create a
`SourceCapture` artifact with raw-source digest + extractor identity linked
`extracted_from` (and a failed capture on resolve errors). A missing source or resolve failure is a
`None`, not a crash. For SQL/warehouse reads, `WarehouseSource`/`TableSnapshot`
pins query/result/temporal/environment identity and verifies restatements
(`verify_table_snapshot` verdicts) — it is an audit capture protocol, not a
`Source` implementation.

## Knowledge-backed retrieval

Use `reactifact-knowledge` when retrieval is over a maintained corpus rather
than a handful of rows. It owns `KnowledgePipeline`, connectors, extractors,
indexes, incremental `DocStore`, archive, offload, jobs and `/knowledge`. This
skill uses the index as a regular source:

```python
# not-run: illustrative — pipeline is built by the ingestion app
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
`max_per_document`, `mmr`, `rerank` and `top_k`; a query-only process can use
`IndexSource.from_index(index, embedder, archive=...)` without a connector;
with `expand="section"|"document"` the archived `Document.metadata` is merged
into each `SourceRef.metadata`, and `resolve_document(ref)` returns the whole
document.
`add_search_sources` and `add_materialize_doc` then work unchanged. The full ingestion
surface, archive and CLI are in `reactifact-knowledge` and
`docs/en/knowledge.md`.

`reactifact.eval` ships retrieval metrics (recall, precision, MRR, nDCG, hit
rate); `reactifact.knowledge.eval` adds `cases_from_dataset` for dataset-driven
retrieval evals.

## Query rewrite (write your own Flow node)

There is deliberately no generic `QueryPlanner` recipe. Rewrite scope, prompts
and output artifacts are domain decisions; a small typed Flow node is clearer
than a configuration DSL. `add_turn_context` supplies `TurnContext` (history,
previous query, digest), `structured_llm` supplies tolerant JSON/retry and the
honest `None` fallback, and `asyncio.gather` covers the composite case.

```python
# not-run: illustrative — app types; ResearchTurn/RewrittenQuery are yours
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked
from reactifact.providers import LLMProvider
from reactifact.recipes import add_turn_context
from reactifact.recipes.conversation import TurnContext
from reactifact.structured import structured_llm


class RewriteBody(BaseModel):
    query: str


async def rewrite_query(
    turn: ResearchTurn,
    ctx: TurnContext,
    llm: LLMProvider | None,
) -> Artifact[RewrittenQuery] | None:
    body = await structured_llm(
        llm,
        schema=RewriteBody,
        system="Rewrite the search query; keep names, resolve pronouns.",
        user=f"History:\n{ctx.history}\n\nQuestion: {turn.text}",
        attempts=1,
        temperature=0.0,
        max_tokens=160,
    )
    query = body.query.strip()[:300] if body else turn.text[:300]
    return Artifact(
        RewrittenQuery(query_id=turn.query_id, search_query=query),
        id=f"rewritten:{turn.query_id}",
    )


flow = Flow("rewrite")
turn = flow.input(ResearchTurn)
context_port = add_turn_context(
    flow,
    source=turn,
    user_type=ResearchTurn,
    assistant_type=Answer,
)
rewritten = flow.node(
    rewrite_query,
    inputs={"turn": turn.readonly(), "ctx": context_port},
    name="rewrite",
)
flow.output(rewritten)
```

A composite rewrite + scope is just two calls in parallel inside one node, or
two Flow nodes whose ports feed a join. `scope`/`domain` routing is not query
rewriting: keep that branch as a normal `Router` node / `node.case(Model)` union.
If a node needs extra context (user, tenant), read it from `CurrentRequest` or
pass it in the prompt builder; do not make a recipe know the domain model.

## Recipes (ready-made patterns)

`reactifact.recipes` ships the recurring agent shapes so you do not re-derive
them. Each builder mounts on a `Flow` and returns typed port(s)/handle(s);
domain hooks stay injectable and deterministic where possible.

| Recipe | Shape |
| --- | --- |
| `add_search_sources` / `search_sources` | source fan-out → idempotent `SourceRef` artifacts |
| `add_materialize_doc` | resolve refs lazily into domain documents with provenance |
| `add_router` | classify into a route with a deterministic fallback |
| `add_approval_gate` | human sign-off before finalizing a report |
| `add_plan_execute` | plan → execute → finish, gating each step on its predecessor |
| `add_reflection_loop` | draft → critique → rewrite, with the accept threshold |
| `add_status_transition` | advance an artifact's `status` via a pure `next_status` |
| `add_scoped_cleanup` / `add_keyed_cleanup` / `add_cleanup_plan` | delete scratch artifacts by scope or stable keys |
| `add_window_summarizer` / `add_window_pruner` / `add_rolling_digest_summarizer` | periodic checkpoints / bounded raw window / growing digest |
| `add_turn_context` / `TurnContext` | one artifact per turn: bounded history, digest, previous query, follow-up flag |
| `add_memory` patterns / `Conversation` / `Transcript` | multi-turn conversation as typed turns |
| `create_tool_agent` | LLM tool loop (blocking or HITL) with a typed finish port |
| `ToolLoop` (core `reactifact.tools`) | plain tool-calling loop inside a node when no reactive tool loop is needed (`run_tool_loop` is deprecated) |
| `find` / `find_all` | pick typed artifacts out of a collected input list |
| `changed_fields` / `downstream_fields` | the "change → rebuild" model |

Import them from `reactifact.recipes`. For multi-turn RAG, `add_turn_context`
is the primitive: downstream nodes consume `TurnContext` instead of taking
`Context` and rebuilding history.

## Where to look

- `references/sources.md` — every source, `SourceRef`, and `add_search_sources`.
- `docs/en/sources.md`, `docs/en/recipes.md`.
- `reactifact-knowledge` — ingestion, connectors, indexes, archive, jobs and
  the `/knowledge` page; `docs/en/knowledge.md` is the narrative guide.
- Examples: `examples/knowledge` (multi-source RAG), `examples/fintech_audit`.
  For formats/jobs see `examples/knowledge_formats` in `reactifact-knowledge`.
