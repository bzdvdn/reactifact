# reactifact vs. LangGraph / CrewAI / ActiveGraph / plain function calls

This page is a comparison, not a pitch. reactifact is pre-1.0 (`0.47.0`), the
ecosystem is one maintainer, and there is no hosted platform, no managed
tracing SaaS, no marketplace of pre-built agents. If any of those are what you
need today, the honest answer is: use LangGraph or CrewAI, they're mature and
well-supported. Read on if the comparison below still tips your way.

![Left: a hand-wired fetch → verify → answer pipeline. Right: reactifact — search_agent and answer_agent each declare only what they consume and produce, wired together by Context, never each other.](../img/wiring.svg)

## TL;DR

| | LangGraph | CrewAI | reactifact |
| --- | --- | --- | --- |
| Primary abstraction | imperative state graph (nodes + edges) | role-based crew of agents | typed **Flow** graph: typed nodes + artifact ports + stages |
| Control flow | you draw it | mostly fixed (sequential/hierarchical) | declared as typed ports/cases/stages; dispatch derived from state changes |
| State | one shared state object, often a `TypedDict` | task outputs passed along | versioned, typed, immutable-per-version artifacts |
| Execution phases | controllable via state/conditional edges | sequential/hierarchical crew | `flow.stage(...)` with quiescence barriers, `reopen`, `wake` |
| HITL | interrupt/checkpoint handlers | manual/limited | `Human[T]` → `PendingQuestion` artifact, resumable in Chat |
| Contracts / tests / evals | separate tools/integrations | separate stack | `flow.validate()`, contracts page, `ScenarioLab`, dataset evals in-package |
| "Why did it say that?" | requires manual logging/checkpoint inspection | not tracked by default | provenance graph (`supported_by`/`derived_from`/…) built in |
| Numbers/calculations | the LLM computes unless you write a tool | same | recipes push calculation into deterministic code, not the model |
| Rollback / branching | checkpointer + manual replay logic | not built in | `context.branch()`, three-way `merge()`, deterministic replay |
| Replay / receipts | checkpoint replay + custom verification | not built in | `context_hash` + `reactifact replay --verify` |
| Maturity / ecosystem | high — used in production widely | high — large community | pre-1.0, one maintainer, small examples set |
| Managed hosting | LangGraph Platform | CrewAI Enterprise | none |
| MCP | via LangChain adapters | via CrewAI adapters | client + server built in (`reactifact.mcp`, `mcp` extra) |

## Where reactifact is *not* the right choice

Being upfront about this matters more than the feature table:

- **You have a genuinely fixed pipeline.** If the steps are always A → B → C
  with no branching by data, a graph framework (or a plain function) is less
  ceremony than modeling artifacts and consumes/produces.
- **You need a managed platform today** — hosted execution, a UI for
  non-engineers, an enterprise support contract. reactifact is a library; there is
  no SaaS behind it.
- **You need a large pre-built agent/tool ecosystem.** LangGraph and CrewAI
  both have more third-party integrations, more Stack Overflow answers, more
  production war stories. reactifact's `Source` abstraction is intentionally
  small (filesystem, CSV, web); vector retrieval lives in the optional
  `reactifact.knowledge` layer (`KnowledgePipeline` + `IndexSource`). `reactifact.mcp`
  ([docs](mcp.md)) reaches any MCP server as a `Tool`, which narrows this for
  tool-calling specifically, but doesn't touch `Source`/retrieval integrations.
- **Your team already has deep LangGraph investment.** Rewriting a working
  system for architectural purity is rarely worth it. reactifact is a better fit
  for a *new* agent, not necessarily a migration target for an old one.

## ActiveGraph: the closest event-sourced neighbour

[ActiveGraph](https://github.com/yoheinakajima/activegraph) is another project
in the same broad space and worth evaluating on its own terms: an event-sourced
graph runtime where objects and typed relations react to an append-only event
log, behaviors are first-class, patches use optimistic concurrency, and runs can
be replayed, forked and structurally diffed. It is Apache-2.0, ships docs, packs
and research papers, and makes fork-and-diff its most differentiated feature.

The difference is mostly which model you want as the foundation:

| Dimension | ActiveGraph | reactifact |
| --- | --- | --- |
| State | append-only event log + graph projection; object/relation types are strings, with optional Pydantic validation via packs | typed Pydantic artifacts in a versioned `Context`; commits + provenance |
| Static contracts | dynamic event subscriptions, predicates and a graph-pattern (Cypher subset) language; relation behaviors | typed ports + lifecycle, `flow.validate()` / `describe()` before a run |
| Control flow | event subscriptions, graph patterns, relation behaviors | typed union + `node.case`, `.where`, `join`/`any_of`, stages with `reopen` |
| Auditability | the event log is the trace; replay, fork-and-diff | provenance graph, `context_sha256`, `AuditReport`, replay, `ScenarioLab`/evals/contracts |
| Ecosystem | docs site, packs, demo apps, papers, community | local-first 3-dependency core; typed HITL, expectations/quarantine, evals and contracts in one runtime |
| Best fit | event-shaped graph workflows, dynamic relations, fork/diff experiments | typed dataflows where schemas, contracts and receipts are the product |

Neither model is a superset of the other. ActiveGraph is stronger where you want
a dynamic graph of objects/relations, event-pattern subscriptions and a
research-driven pack ecosystem; reactifact is stronger where you want Pydantic
types to be the graph contract, compile-time validation, provenance receipts,
replayable scenarios and typed HITL without pulling a larger stack. We also
ship a small offline [`fork_and_diff.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/fork_and_diff.py) example
showing checkpoint → forks → structural diff with no duplicate calls for the
shared prefix.

## Where the difference actually matters

### 1. The state model: a dict vs. typed, versioned artifacts

A typical LangGraph app keeps one shared state object (often a `TypedDict`) that
every node can read and mutate. That's flexible, but it means "what shape does the state have
right now" is a runtime fact, not something the type checker can verify, and
"who last touched this field" is not tracked unless you add it yourself.

reactifact artifacts are pydantic models. Every artifact has a type, an id, a
version, and a `created_at`. Nothing is deleted-and-overwritten in place — an
`Update` produces a *new* version, so `context.diff(v1, v2)` is a real,
inspectable operation, not something you have to reconstruct from logs.

### 2. Control flow: an imperative wired graph vs. a typed reactive Flow graph

Both frameworks have nodes and a graph. The difference is *what the graph is
made of and who owns control flow*. A LangGraph graph is the orchestration:
you write `add_edge` / `add_conditional_edges` and a shared state dict; the node
routing is imperative wiring you maintain by hand. That is direct when there is
one path. It becomes a combinatorial wiring exercise once paths multiply — a
real knowledge-agent question ("why did infra costs jump in Q2?") might need
Confluence *and* GitLab *and* a CSV calculation *and* human confirmation, and
the *next* question needs a different subset.

Reactifact's `Flow` is also a graph, but its edges are typed artifacts and
lifecycle ports. Nodes declare typed inputs (`Artifact[T]`, collections,
optional reads) and typed returns; `Flow.join` / `any_of` / `node.case` express
fan-in, alternatives and branches, and `flow.stage(...)` adds named execution
phases with quiescence barriers and optional re-entry. The runtime then derives
which node can run from **which artifacts actually exist**, rather than from a
`Command(goto=...)` instruction. Two nodes never need to know each other's
names; they compose when one produces a type the other consumes. The graph
still gets static contracts and validation (`flow.validate()`, `flow.describe()`)
before a run, and `viz.blueprint()` renders it — but the graph doubles as the
versioned, provenance-aware state model instead of a separate orchestration
layer. See [Why reactifact](why-reactifact.md) for the full argument.

### 3. Provenance: bolt-on vs. built-in

"Why did the agent answer this?" in LangGraph/CrewAI usually means reading
logs, message history, or a custom trace you added yourself. There's no
first-class notion of "this Answer artifact is *derived from* this Evidence,
which was *extracted from* this Doc."

In reactifact, `effects.create(...).link("supported_by", evidence)` is a normal
part of writing a step, and the resulting graph is queryable:
`context.related(answer.id, "supported_by")`, or rendered as a Mermaid graph
via `context_to_mermaid()`. This isn't a logging add-on — it's the same
mechanism the runtime uses to decide what to re-run after a rollback.

### 4. Determinism: the model computes vs. the model reasons

Ask an LLM to compute `sum(gpu_cost) / sum(total_cost)` inline in a chat
completion and it will confidently produce a number that is sometimes wrong —
this is not a prompting problem, it's what generative token-by-token math
does. Both LangGraph and CrewAI leave this entirely up to you (write a tool,
remember to call it, remember to trust its output over the model's).

reactifact's design bias — not a hard rule — is that a node doing arithmetic
over structured data (a CSV, a query result) should compute it in plain Python
and hand the LLM the *result* to explain, not the raw numbers to guess from.
The [`knowledge` example](examples.md) does exactly this: the LLM writes the
prose, `calc.py` does the arithmetic.

### 5. Rollback and branching: checkpointer vs. git-like context

LangGraph has checkpointers for persistence and time-travel through
checkpoint history. reactifact's `Context` is versioned more literally: you can
`context.branch()` to fork a parallel exploration, run different agents on
each fork, and three-way `merge()` them back — see
[Branching](branching.md) and the `forklab` example, which runs two
strategies on their own forks and merges the result.

## If you're evaluating both

A reasonable trial: take one agent from your LangGraph/CrewAI project that
does non-trivial branching (not a fixed 3-step pipeline) and port just that
one to reactifact. If the artifact model and reactive dispatch make that agent's
logic *shorter and more honest about failure* (no silent wrong-number
hallucination, real "why" for its answer), the rest of the system is probably
worth porting too. If it mostly adds ceremony for a genuinely linear flow,
that agent was never the graph-heavy case reactifact is built for.

## Starting from scratch (nothing to port)

The trial above assumes an existing graph to compare against. If you don't
have one, the equivalent test doesn't need a pre-existing project — it needs
a *third* thing to wire in after the fact:

1. Pick a question that genuinely needs two independent things combined (a
   CSV number and a doc lookup, say — not a fixed A→B pipeline).
2. Write it as two `Flow.node` callables that declare only their typed inputs
   and outputs — the [front-page example](index.md)'s two-node snippet
   (`find_evidence`/answer) is the shape. Neither should import or reference
   the other by name.
3. Now add a *third* agent for a follow-up question that needs a different
   subset of the same data — without touching the first two agents' code.

If step 3 composes cleanly, that's the actual claim on this page, not a
marketing line — [open a discussion](https://github.com/bzdvdn/reactifact/discussions)
with what you built (or where it didn't compose the way this page claims);
that's a faster way to get a straight answer than reading more docs, and it's
exactly the kind of report that makes this comparison more honest over time.
