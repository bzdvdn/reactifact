---
name: reactifact-from-crewai
description: Migrate CrewAI crews, agents, tasks, tools and flows to reactifact, or run reactifact next to CrewAI through MCP. Use whenever the user mentions CrewAI, crew/role/goal/backstory, kickoff(), sequential or hierarchical processes, CrewAI flows, or wants the same multi-agent workflow with typed artifacts, provenance, budgets, HITL and deterministic replay. Not for greenfield reactifact design (use `reactifact`).
---

# Migrating from CrewAI to reactifact

The core shift: CrewAI coordinates **role-based agents and tasks** through a
crew process; reactifact stores **typed artifacts** in a `Context` and derives
the next runs from which ports receive artifacts. Keep the domain and the
collaboration intent; replace mutable task outputs with typed artifacts and
explicit provenance.

## Concept map

| CrewAI | reactifact |
| --- | --- |
| `Agent(role=, goal=, backstory=)` | a typed Flow node or `create_tool_agent`; persona lives in the prompt/resources |
| `Task(description=, expected_output=)` | a node that consumes typed inputs and returns/links one typed model |
| `Crew(agents=, tasks=, process=)` | a `Flow` graph with explicit ports; run it with `flow.run`/`flow.compile` |
| sequential/hierarchical process | state-driven generations; use `add_router`, `add_approval_gate` or union `node.case(...)` for explicit supervision |
| `kickoff()` / `kickoff_async()` | `flow.run(seed)` / `await flow.arun(seed)` (or `app.chat(...)` for sessions) |
| `crewai_tools` / `BaseTool` | `reactifact.tools.Tool`, `@tool`, or any MCP tool via `reactifact.mcp` |
| CrewAI memory | `Context` + `SessionStore`; long-term facts via `recipes.MemoryStore` |
| CrewAI knowledge | `reactifact.knowledge` (`KnowledgePipeline`, `IndexSource`) or `Source`s |
| CrewAI Flow (`@start`, `@listen`, `@router`) | typed ports + `node.case(Model)` union branches + `add_router`; HITL via `Human[T]` / approval recipes |
| human input / approval | `Human[Answer]` → `PendingQuestion` + `ctx.resume(...)`; tool agents with `create_tool_agent(..., hitl=True)` |
| max_iter / max_rpm / guardrails | `Budget(max_runs, max_seconds, max_tool_calls, max_tokens)` + `GuardrailPolicy`, `authz`, `quota`, `retry` |

## Porting recipe

1. **Name the artifacts.** Each task's `expected_output` becomes a pydantic
   model (`Answer`, `Report`, `Decision`) in the `Context`; the crew input is a
   typed `flow.input(...)`.
2. **Turn each task into a Flow node.** Its description becomes the prompt
   (`llm_step`/`create_tool_agent` or a custom node); `context`/`outputs` become
   typed parameters bound through `inputs={...}`; deterministic calculation
   stays Python code, not the model's arithmetic.
3. **Replace crew wiring with ports.** No manager loop is required for
   independent tasks: bind ports explicitly; use `flow.join(...)` when one node
   needs several artifacts, and `node.case(Model)` / `add_router` for explicit
   routing.
4. **Make re-runs idempotent.** Return `Artifact(..., id=stable_id)` (or
   `Updated` with `expected_version`) so retries refresh rather than duplicate.
5. **Link provenance.** Return `Linked(Artifact(...), links=((SUPPORTED_BY,
   evidence),))`; replay and `context_hash` then make the result auditable.
6. **Add a budget and HITL.** Set `Budget(...)` on the app; model approvals as
   `Human[T]` or `create_tool_agent(..., hitl=True)` rather than ad-hoc
   callbacks.

## Minimal task → Flow node

```python
from pydantic import BaseModel
from reactifact import Flow, RunConfig, RuntimeResources


class Ticket(BaseModel):
    text: str


class Decision(BaseModel):
    verdict: str
    reason: str


async def decide(ticket: Ticket) -> Decision:
    # deterministic policy first; an LLM may phrase the reason separately
    if "refund" in ticket.text.lower():
        return Decision(verdict="approve", reason="refund policy covers this request")
    return Decision(verdict="escalate", reason="needs a human check")


flow = Flow("support")
ticket = flow.input(Ticket)
out = flow.node(decide, inputs={"ticket": ticket}, name="decide")
flow.output(out)
app = flow.compile(config=RunConfig(resources=RuntimeResources()))

result = app.run(Ticket(text="I need a refund"))
decision = result.latest(Decision)
assert decision is not None and decision.data.verdict == "approve"
```

For an LLM task, use `recipes.llm_step` or `create_tool_agent`; for sessions use
`app.chat(...)`.

## Coexist with an existing CrewAI app

Do not rewrite the whole crew at once. Expose a reactifact flow or application
as an MCP tool (`create_mcp_server([app.as_tool()], name="my-app")`) and call
it from a CrewAI tool, or call CrewAI tools through an MCP server inside a
reactifact `Tool`; keep CrewAI for orchestration where it works and move the
calculation, provenance and audit-critical nodes first. The migration is
incremental: one typed boundary at a time.

## Where to look

- `docs/en/comparison.md`, `docs/en/migrating.md` — trade-offs and the general
  migration path.
- `docs/en/recipes.md` — `llm_step`, `add_search_sources`, `add_materialize_doc`,
  `add_router`, `add_reflection_loop`, `MemoryStore`.
- `docs/en/durability.md` — sessions, outbox and deadlines.
- `examples/crew/` — a runnable CrewAI-style support crew port.
