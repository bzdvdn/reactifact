# Why reactifact

This is the design argument behind the API: why a typed reactive runtime instead
of an imperative graph, a shared mutable state object, or a pile of logs around
an LLM call.

> **In one paragraph.** Reactifact starts from typed artifacts and the nodes
> that transform them. The runtime derives the next step from which artifacts
> exist, commits one atomic patch per node, keeps a queryable provenance chain
> and records a reproducible `context_sha256`. The same `Flow` runs as a script,
> an HTTP service, a chat session or a daemon — without changing the model or
> maintaining a second graph definition.

## Three problems it responds to

1. **The graph becomes a second implementation.** A fixed `fetch -> verify ->
   answer` shape is fine as a diagram, but real support, ops and finance
   questions take different paths for different inputs. Hand-maintained edges
   turn into a second copy of the business logic.
2. **One mutable state object hides the contract.** A shared `TypedDict` is
   convenient for three nodes. Then every node can read or write everything,
   the shape is a runtime fact rather than a checked contract, and “who changed
   this field?” becomes log archaeology.
3. **A trace is not a receipt.** A transcript of messages does not explain why a
   calculated number appeared or let CI re-run the exact state later.

## The bet: types are the graph

A `Flow` declares typed inputs and mounts typed Python nodes. A node's parameters
are reads; its return annotation is its output contract. The runtime wakes
dependent nodes from **artifact existence and lifecycle events**, not from a
`Command(goto="node")` instruction.

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Draft(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def draft(question: Question) -> Draft:
    return Draft(text=question.text.strip())


def finish(draft: Draft) -> Answer:
    return Answer(text=draft.text.upper())


flow = Flow("qa")
question = flow.input(Question)
answer = flow.chain(question, draft, finish)
flow.output(answer)

result = flow.run(Question(text="hello"))
print(result.latest(Answer).data.text)  # HELLO
```

Nodes only know the artifacts they consume and produce. They do not import each
other by name, so adding a branch or a new source later does not require editing
existing node wiring. Read [Quickstart](quickstart.md) for the full `Flow` +
`Application` surface and [Cookbook](cookbook.md) for task-first recipes.

## What follows from that bet

### Control flow is data, not string targets

There is no `Command(goto=...)` — a union return plus `node.case(Model)` or a
port `.where(...)` selects the branch. Static branches are `flow.fanout(...)` /
`flow.any_of(...)` / `flow.join(...)`; dynamic batches are a node returning
`list[Artifact[T]]` or the `map_reduce` recipe. A late stage can return to an
earlier one with `flow.stage(..., reopen=True)` plus a feedback artifact.

The full mapping — including `Send`, interrupts and loops — is in
[Control flow](control-flow.md).

### No single `TypedDict` state

`Context` holds typed, versioned artifacts instead of one shared dictionary:

| LangGraph-style state | reactifact |
| --- | --- |
| one shared object, often `TypedDict` | many typed artifacts, each with id/version |
| nodes read/mutate keys | nodes declare typed inputs (`T`, `Artifact[T]`, `list[Artifact[T]]`) |
| shape checked by convention | Pydantic validation at commit + `flow.validate()` before a run |
| “who changed this?” via logs | provenance relations recorded with commits |
| parallel writes need reducers | multiple producers are normal; one atomic patch per node |

If the domain really is one document, model it as one artifact — the runtime does
not force every node to carry the whole world.

### Returned changes, one atomic patch

A node never mutates `artifact.data` or builds a `Patch` by hand. It returns a
typed result: a Pydantic model, `Artifact`, `Linked`, `Updated`, `Deleted`,
`Human`, `Outbox`, or a list/tuple of them. The runtime compiles the whole
returned set into one atomic patch — all of it lands, or none does.

```python
# not-run: illustrative
from reactifact import Artifact, Linked, SUPPORTED_BY


def answer(question: Artifact[Question], evidence: Evidence) -> Linked[Artifact[Answer]]:
    return Linked(
        Artifact(Answer(text=question.data.text), id=f"answer:{question.id}"),
        links=((SUPPORTED_BY, evidence),),
    )
```

`Effects` remains a low-level escape hatch for batched/conditional writes inside
a node body; ordinary code returns values.

### Provenance and replay are part of the runtime

Because the same patch records reads, writes and explicit links, “why did it say
that?” is a query:

```python
# not-run: illustrative — answer is the returned artifact
context.sources(answer)
context.related(answer.id, "supported_by")
```

Every run also has a canonical state hash (`context_sha256`) and can be verified
with `reactifact replay --verify`; a production trace turns into a regression
scenario through `TraceScenario` / `ScenarioLab`. See [Replay](replay.md),
[Testing](testing.md) and the offline [`reliability_proof.py`](https://github.com/bzdvdn/reactifact/blob/master/examples/reliability_proof.py)
example.

## One model at every size

| Need | Same building blocks |
| --- | --- |
| a script or job | `Flow` + `flow.run()` or `flow.compile(...).run()` |
| an HTTP service | the same app + `app.http()` |
| a conversation | the same app + `app.chat(store=...)` |
| a daemon or MCP server | `app.daemon(...)`, `create_mcp_server(...)` |
| branches / joins / dynamic work | `node.case`, `where`, `flow.fanout` / `join`, `list[Artifact[T]]`, `map_reduce` |
| a known pattern | `reactifact.recipes` (`llm_step`, `add_router`, `add_plan_execute`, `add_reflection_loop`, …) |
| RAG / tools | `reactifact.knowledge`, `@tool`, `create_tool_agent`, `ToolLoop` |
| human approval | `Human[T]` / `PendingQuestion` / approval recipes |
| testing & evaluation | `ScenarioLab`, `Dataset`, deterministic metrics, LLM judges, `reactifact check` |
| operations | trace store/dashboard, contracts page, online eval, metrics, replay |

There is no “simple mode” that has to be replaced by an “advanced mode”. A
one-node Flow is still a Flow; adding a branch, a tool loop or a session does not
change the model.

## What 0.47 added to the same model

The core did not change; the operational loop around it matured:

- `flow.chain(...)` / `flow.fanout(...)` typed wiring sugar;
- `ToolPolicy` → HITL bridge, approval schemas and typed `Chat.respond`;
- contracts schema v2 with historical `as_of` / `review_within` views,
  Expectations dashboard, snapshot/diff;
- explicit quarantine markers, owner propagation, review queue and bounded
  retention;
- `create_observability_router` / `mount_observability` for traces, contracts,
  metrics, online eval and knowledge under one prefix/auth;
- live SSE trace updates, multi-run compare, trace-to-scenario redaction;
- shared `PostgresPool` and real-PostgreSQL conformance, business-key effect
  ledger + outbox dispatcher, provider token counters, token-aware compaction,
  warehouse table snapshots and attestation verifiers.

See [Changelog](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md)
and [Claims & proof](claims.md).

## The graph still exists — you just do not draw it

There is always a dependency graph underneath: typed ports and artifacts are
edges, and the runtime walks it. The difference is **authorship**. You declare
typed ports and nodes; the graph cannot drift from code, and every execution
produces the evidence that the state and its path matched those declarations.

## When reactifact is not the answer

- **A truly fixed script.** If the sequence never depends on data, plain Python
  is simpler and shorter.
- **A managed platform today.** reactifact is a library: no hosted execution,
  admin UI or enterprise support contract.
- **Deep existing LangGraph investment.** Rewriting a working graph for
  architectural purity rarely pays; reactifact is best for a new agent or an
  incremental migration. See [Control flow](control-flow.md) for the bridge.
- **A large pre-built connector/vector-store ecosystem.** LangChain/LlamaIndex
  are broader; reactifact is deliberately small, code-first and has three core
  dependencies.
- **You want an event-sourced object graph with dynamic relation behaviors and
  fork-and-diff as the primary model.** [ActiveGraph](https://github.com/yoheinakajima/activegraph)
  is a closer fit; see the honest comparison in [Comparison](comparison.md).
- **No interest in determinism, provenance or audit.** If “the model figured it
  out” is enough, this ceremony is not buying anything.

Everything else — assistants that gather evidence, verify claims, calculate in
Python, respect budgets, ask humans and can be audited later — is the case
reactifact is built for.

## Proof and next steps

- Run the offline proof: `uv run python -m examples.reliability_proof`
- Fork a checkpoint and diff alternatives: `uv run python -m examples.fork_and_diff`
- Read the task-first recipes in the [Cookbook](cookbook.md)
- See [Comparison](comparison.md) for LangGraph, CrewAI and ActiveGraph
