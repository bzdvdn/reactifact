---
name: reactifact-rag
description: Retrieve external content in reactifact — configure Sources (filesystem, CSV, web), fan out with fan_out_sources, materialize documents with provenance, resolve citations, and compose RAG, routing, plan-execute and reflection recipes. Use whenever a reactifact pipeline must search files/documents/the web, do retrieval-augmented generation, resolve citations, or when the user mentions sources, retrieval, RAG, or a scout/resolver step. For corpus ingestion, connectors, indexes, jobs and archives use reactifact-knowledge. Not for prompt or tool-loop design (reactifact-llm).
---

# Retrieval and recipes in reactifact

Retrieval is a **source capability**, not agent logic. A `Source` knows how to
`search(query)` and `resolve(ref)`; an agent just consumes a question and asks
its sources. This keeps the search mechanics (keyword, vector, SQL, HTTP) out of
the pipeline and swappable per environment.

## Sources

Register sources on `RuntimeResources(sources={...})`; an agent retrieves via
`fan_out_sources` and materializes via `materialize_doc`.

| Source | Search |
| --- | --- |
| `FileSystemSource(root, source_id=..., scorer=...)` | lexical over `.md`/`.txt` |
| `CSVSource(root, source_id=..., scorer=...)` | lexical over rows; `resolve` returns a row dict |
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
import asyncio
from pydantic import BaseModel
from reactifact import Application, Context, Effects, RuntimeResources
from reactifact._step import step
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.recipes import fan_out_sources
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


@step(produces=(Note, SourceRef))
async def scout(context: Context, question: Question, effects: Effects) -> None:
    # fan_out_sources also writes SourceRef artifacts into the same effects.
    refs = await fan_out_sources(context, question.text, owner_id="q1")
    for ref in refs:
        effects.create(Note(text=f"{ref.title} (score={ref.score})"))


ctx = Context(
    resources=RuntimeResources(
        sources={"memory": MemorySource(["gpu costs guide", "cpu notes"])}
    )
)
ctx.create(Question(text="gpu costs"))
agent = Group(steps=[scout], on=Question, name="scout")
pipeline = Pipeline(seed_type=Question)
pipeline.mount(agent)
app = pipeline.to_application(validate=False)
app.run_context(ctx)

assert ctx.list_artifacts(Note)              # ranked hits became artifacts
assert ctx.list_artifacts(SourceRef)         # the refs were created too
```

`fan_out_sources` polls every configured source, ranks by score, and writes
**idempotent** `SourceRef` artifacts (`id=f"ref:{stable_id}:{owner}"`) into the
current effects — a repeated fan-out for the same owner is a create-or-refresh,
not a duplicate. `on_start`/`on_count` hooks let you announce progress.

To turn a ref into a real document with provenance, call `materialize_doc`:

```python
# not-run: illustrative
from reactifact import Artifact, Context
from reactifact._step import Emit, step
from reactifact.recipes import materialize_doc


@step
async def answer(
    context: Context,
    ref: Artifact[SourceRef],
) -> Emit | None:
    doc = await materialize_doc(
        context, ref, lambda ctx, source, content: Document(text=content)
    )
    if doc is None:
        return None
    return Emit(
        Answer(text=summarize(doc.text)),
        links=(("supported_by", ref),),
    )
```

It creates the document with a stable id and links it `materialized_from →
SourceRef` (configurable relation). A missing source or resolve failure is a
`None`, not a crash.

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
`fan_out_sources` and `materialize_doc` then work unchanged. The full ingestion
surface, archive and CLI are in `reactifact-knowledge` and
`docs/en/knowledge.md`.

`reactifact.eval` ships retrieval metrics (recall, precision, MRR, nDCG, hit
rate); `reactifact.knowledge.eval` adds `cases_from_dataset` for dataset-driven
retrieval evals.

## Query rewrite (write your own step)

There is deliberately no generic `QueryPlanner` recipe. Rewrite scope, prompts
and output artifacts are domain decisions; a small `Step` is clearer than a
configuration DSL. `TurnContext` supplies the history, `structured_llm` supplies
tolerant JSON/retry and the honest `None` fallback, and `asyncio.gather` covers
the composite case.

A standalone rewrite:

```python
# not-run: illustrative — ResearchTurn/RewrittenQuery/key are app types
from pydantic import BaseModel
from reactifact._step import Ensure, Step
from reactifact.providers import LLMProvider
from reactifact.recipes import TurnContext
from reactifact.structured import structured_llm

class RewriteBody(BaseModel):
    query: str

class RewriteQuery(Step):
    produces = (RewrittenQuery,)

    async def run(
        self,
        turn: ResearchTurn,
        ctx: TurnContext,
        llm: LLMProvider | None,
    ) -> Ensure:
        body = await structured_llm(
            llm,
            schema=RewriteBody,
            system="Rewrite the search query; keep names, resolve pronouns.",
            user=f"History:\n{format_recent(ctx.history)}\n\nQuestion: {turn.text}",
            attempts=1,
            temperature=0.0,
            max_tokens=160,
        )
        query = body.query.strip()[:300] if body else turn.text[:300]
        return Ensure(
            RewrittenQuery(query_id=turn.query_id, search_query=query),
            id=RewrittenQueryKey(turn.query_id),
        )
```

A composite rewrite + scope is just two calls in parallel:

```python
# not-run: illustrative — app types; domain routing stays a separate step
import asyncio

rewrite, scope = await asyncio.gather(
    structured_llm(llm, schema=RewriteBody, system=..., user=..., attempts=1),
    structured_llm(llm, schema=ScopeBody, system=..., user=..., attempts=1),
)
return Ensure(
    QueryPlan(
        query_id=decision.query_id,
        search_query=rewrite.query if rewrite else decision.query[:300],
        scope=scope.scope if scope else "in_scope",
    ),
    id=QueryPlanKey(decision.query_id),
)
```

`scope`/`domain` routing is not query rewriting: keep the branch that chooses
meta/rag/smalltalk/off-topic as a normal `Router`/`Pipeline.branch`. If a step
needs extra context (user, tenant), read it from `CurrentRequest` or pass it in
the prompt builder; do not make the recipe know the domain model.

## Recipes (ready-made patterns)

`reactifact.recipes` ships the recurring agent shapes so you do not re-derive
them. Each is effects-based and LLM-free where it can be; the domain supplies
the hooks.

| Recipe | Shape |
| --- | --- |
| `fan_out_sources` / `materialize_doc` | retrieval + provenance (above) |
| `Router` | classify into a route with a deterministic fallback |
| `Pipeline.branch` | mutually exclusive case agents over one artifact field: `pipeline.branch(on=..., key=..., cases={...})` |
| `PlanExecute` | plan → execute → finish, gating each step on its predecessor |
| `ReflectionLoop` | draft → critique → rewrite, with the accept threshold |
| `StatusMachine` | advance an artifact's `status` via a pure `next_status` |
| `ApprovalGate` | human sign-off before finalizing |
| `EphemeralCleanup` / `PrefixedEphemeralCleanup` / `ScopedCleanup` | delete a turn's scratch artifacts, by type or by shared scope |
| `add_window_summarizer` / `add_rolling_digest_summarizer` | periodic checkpoints / one growing digest (the bounded-window choice) |
| `Conversation` / `Transcript` | multi-turn conversation as typed turns |
| `TurnContext` / `TurnContextStep` | one artifact per turn: bounded history, digest, previous query, follow-up flag |
| `run_tool_loop` | a plain tool-calling loop (no full `ToolUseGroup`) |
| `find` / `find_all` | pick typed artifacts out of `inputs` |
| `changed_fields` / `downstream_fields` | the "change → rebuild" model |

Import them from `reactifact.recipes`. Deterministic helpers only — no hidden
LLM calls. For multi-turn RAG, `TurnContextStep` is the primitive: downstream
steps consume `TurnContext` instead of taking `Context` and rebuilding history;
use `Select.all().unscoped()` on a step-scoped history read when a step needs every turn.

## Where to look

- `references/sources.md` — every source, `SourceRef`, and `fan_out_sources`.
- `docs/en/sources.md`, `docs/en/recipes.md`.
- `reactifact-knowledge` — ingestion, connectors, indexes, archive, jobs and
  the `/knowledge` page; `docs/en/knowledge.md` is the narrative guide.
- Examples: `examples/knowledge` (multi-source RAG), `examples/fintech_audit`.
  For formats/jobs see `examples/knowledge_formats` in `reactifact-knowledge`.
