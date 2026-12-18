# Migrating from LangGraph / CrewAI / LlamaIndex / plain Python

You don't move everything at once. The recommended path is **port one piece,
keep it running next to the old code, and grow from there** — reactifact is a
library and composes with whatever already works. The [port matrix](port-matrix.md)
maps patterns to examples.

If you take one idea away:

> **State is primary, execution is derived.** Instead of drawing edges, you
> declare typed artifacts, input/output ports and node callables; the runtime
> decides what runs from state changes.

If you are upgrading reactifact itself, see the migration guides linked from
[release notes](release.md) and [migration 0.40](migration-0.40.md).

## 1. Concept map

| You have (LangGraph / LangChain / CrewAI / LlamaIndex) | reactifact |
| --- | --- |
| node + `add_edge` / conditional edges | `Flow` node + typed port; routes are union `node.case(Model)` or `add_router` |
| shared `TypedDict`/dict state mutated by nodes | typed versioned `Artifact`s in `Context` |
| reducer (`Annotated[list, add]`) | returned models/`Artifact`/`Linked`/`Updated` compiled into one atomic patch |
| checkpointer / thread state | `Context` (git-like), `SessionStore`, `context.branch()`/`merge()` |
| `interrupt()` / `Command(resume=…)` | `Human[T]` → `PendingQuestion`, resumed with `ctx.resume(question_id, ...)` |
| subgraph / nested agent | `AgentAsTool` (isolated nested runtime) or `context.branch()` |
| conditional router / supervisor | `node.case(Model)` / `flow.any_of` / `flow.join`, or `add_router` / `add_approval_gate` |
| RAG chain | `Source` + `add_search_sources` + `add_materialize_doc` + `llm_step`/structured node |
| tool loop (`create_react_agent`) | `create_tool_agent` (blocking/HITL) or `run_tool_loop` inside a node |
| `MemorySaver` + summary node | message artifacts + `add_window_pruner` / `add_rolling_digest_summarizer` / `ChatMemory` |
| callbacks / LangSmith / Langfuse | native traces (`reactifact.tracing`) + `redactor=`, export to Langfuse/OTLP/Postgres |

## 2. Port one node (before → after)

```python
# before: mutate a shared state dict
def classify(state):
    return {"route": "billing" if "invoice" in state["text"] else "general"}

def answer(state):
    return {"reply": llm(state["text"], route=state["route"])}

graph.add_edge(START, "classify")
graph.add_edge("classify", "answer")
```

In reactifact the edges are typed ports; the second node runs because the first
returned `Route`:

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow, Linked


class Question(BaseModel):
    text: str


class Route(BaseModel):
    query_id: str
    kind: str


class Reply(BaseModel):
    text: str


def classify(question: Artifact[Question]) -> Route:
    kind = "billing" if "invoice" in question.data.text.lower() else "general"
    return Route(query_id=question.id, kind=kind)


def answer(route: Artifact[Route]) -> Linked[Artifact[Reply]]:
    return Linked(
        Artifact(Reply(text=f"{route.data.kind}: …"), id=f"reply:{route.id}"),
        links=(("derived_from", route),),
    )


flow = Flow("support")
question = flow.input(Question)
routed = flow.node(classify, inputs={"question": question}, name="classify")
out = flow.node(answer, inputs={"route": routed}, name="answer")
flow.output(out)
```

Two things are the real work:

- **Eligibility is a state decision.** The old graph said "answer runs after
  classify"; here `answer` runs because a `Route` artifact exists. If a node
  needs to conditionally skip work, it returns `None`.
- **Stable ids.** `f"reply:{route.id}"` makes retries idempotent. Check
  `context.get(id)` before creating if the node can re-run.

## 3. State dict → artifacts

```python
# before: one growing dict
state["facts"].append({"text": "...", "source": url})

# after: typed artifacts + provenance
from reactifact import Artifact, Linked

fact = Linked(
    Artifact(Fact(text="...", source=url)),
    links=(("extracted_from", doc),),
)
```

Nothing is mutated in place: an update is a new version, so `context.diff(v1,
v2)` is real and provenance (`supported_by`/`derived_from`/…) is the graph the
runtime uses. See `changed_fields` / `downstream_fields` for change → rebuild.

## 4. Checkpointing, threads, time-travel

- Persist conversations with `SessionStore(FileKVBackend(...))` + `Chat`.
- Fork with `context.branch()`, run different flows on each fork, `merge()` with
  `MergeConflict` when both forks touch the same artifact.
- Reproduce state with `reactifact.replay` / `replay_context`; pin a run's
  fingerprint with `reactifact.audit.context_hash`.

## 5. Interrupts → human-in-the-loop

```python
# in a typed Flow node
from pydantic import BaseModel
from reactifact import Human


class Approval(BaseModel):
    approved: bool


def ask(report: Report) -> Human[Approval]:
    return Human("Approve the refund?", kind="approve")


# from your HTTP handler / CLI
ctx.resume(question.id, {"approved": True})
```

The pending question is an artifact; tool agents with `hitl=True` and
`@tool(destructive=True)` use the same approval path.

## 6. RAG chain → sources

```python
from reactifact import Flow
from reactifact.recipes import add_materialize_doc, add_search_sources

flow = Flow("rag")
question = flow.input(Question)
refs = add_search_sources(flow, source=question, owner_id="q1", limit=5)
docs = add_materialize_doc(flow, source=refs, doc_type=Doc)
```

The starter app (`examples/starter_app/agents/rag.py`) wires these as typed
Flow nodes; `examples/knowledge` shows the full retrieval/evidence/answer flow.
Retrieval is a `Source` capability; swap source or add `IndexSource` without
rewriting the graph.

## 7. Tool loops

- Reactive agent with typed output: `create_tool_agent(..., finish=build_answer,
  hitl=True/False)` (`examples/devops`).
- OpenAI-native `tools`/`tool_calls`: `reactifact.tools.native` or
  `recipes.run_tool_loop` inside a node (bounded, parallel, mandatory-tool aware).
- Budgets and honest failure: `Budget(max_runs=…, max_tool_calls=…)`; nodes
  return `None` instead of guessing.

## 8. Don't go all-or-nothing (interop)

- **Call reactifact from a node.** Build a `Context`, run a compiled Flow, return
  the result — move one auditable/calculating node at a time.
- **Expose reactifact as MCP.** `app.as_tool(...)` wraps an `Application` as a
  `Tool`; `create_mcp_server([app.as_tool()], name="my-app")` serves it to any
  MCP client while existing orchestration stays intact.
- **Coexist by concern.** Keep orchestration where it works; use reactifact
  where provenance, determinism and auditability matter most.

## 9. Ops mapping

| Concern | reactifact |
| --- | --- |
| tracing | `Tracer(store=TraceStore(...))`, `LangfuseTracer`, `OTLPTracer`, `PostgresStore`; scrub with `RuntimeResources(redactor=…)` |
| sessions | `SessionStore` over `FileKVBackend`/`SQLiteKVBackend`/`PostgreSQLKVBackend` |
| budgets/limits | `Budget(max_runs, max_seconds, max_iterations, max_tool_calls, max_tokens, max_cost)` |
| error policy | fail-loud by default; `RunConfig(isolate_errors=True, on_agent_error=…)` opts into partial progress |
| per-request data | `Runtime.arun(request={...})` / `Chat.invoke(..., request=...)` |
| resource lifecycle | `RuntimeResources.scope(factory)` / `async with` app lifespan |

## 10. Migration checklist

- [ ] Every intermediate value is a **typed artifact**, not a dict/`TypedDict`.
- [ ] Each transformation is a typed Flow node; no node calls another directly.
- [ ] Eligibility is a port/join or `return None`, not implicit scheduling order.
- [ ] Ids are stable and re-derivable (`f"answer:{qid}"`, `Artifact(..., id=...)`).
- [ ] Derived artifacts link to inputs (`Linked(...)` or `provenance=`).
- [ ] Model calls go through `llm_step`/`structured_llm`/`llm_reply`; `None` on
      failure with an honest fallback.
- [ ] A `Budget` is set for production runs.
- [ ] Human steps return `Human[T]`, resumed via `ctx.resume`.
- [ ] Sessions use `SessionStore`; resources are built per loop/lifespan.
- [ ] Tracing is wired (`Tracer(store=...)`) and `redactor=` set for sensitive data.

## 11. Gotchas

- **There is no `add_edge`.** The edge is a typed port or `node.case(Model)`.
- **Return changes; don't mutate.** Return a model/`Artifact`/`Linked`/`Updated`/
  `Deleted`; use `Context`/`Effects` only as documented escape hatches.
- **Artifacts aren't messages.** Build model input from typed products/`Transcript`,
  not a free-floating string list.
- **Determinism is a habit.** Stable ids, sorted collections, no timestamps in
  content hashes; `context_hash` then makes runs comparable.

## 12. Where to look next

- [Port matrix](port-matrix.md)
- [Quickstart](quickstart.md)
- [Patterns](patterns.md) / [Recipes](recipes.md)
- [Scheduler semantics](scheduler-semantics.md)
