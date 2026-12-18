---
name: reactifact-from-crewai
description: Migrate CrewAI crews, agents, tasks, tools and flows to reactifact, or run reactifact next to CrewAI through MCP. Use whenever the user mentions CrewAI, crew/role/goal/backstory, kickoff(), sequential or hierarchical processes, CrewAI flows, or wants the same multi-agent workflow with typed artifacts, provenance, budgets, HITL and deterministic replay. Not for greenfield reactifact design (use `reactifact`).
---

# Migrating from CrewAI to reactifact

The core shift: CrewAI coordinates **role-based agents and tasks** through a
crew process; reactifact stores **typed artifacts** in a `Context` and derives
the next runs from which artifacts exist. Keep the domain and the collaboration
intent; replace mutable task outputs with typed artifacts and explicit
provenance.

## Concept map

| CrewAI | reactifact |
| --- | --- |
| `Agent(role=, goal=, backstory=)` | `Group`/`Step` with a system prompt and typed inputs/outputs; persona lives in the prompt/resources |
| `Task(description=, expected_output=)` | a `Step` that consumes typed artifacts and produces/ensures one typed model |
| `Crew(agents=, tasks=, process=)` | `Pipeline` (wired with `pipeline.on` / `Group`); run it with `Application` |
| sequential/hierarchical process | state-driven generations; use `recipes.Router`/`ApprovalGate`/`Pipeline.branch` for explicit supervision |
| `kickoff()` / `kickoff_async()` | `app.run(seed)` / `await app.arun(seed)` (or `app.chat(...)` for sessions) |
| `crewai_tools` / `BaseTool` | `reactifact.tools.Tool`, `@tool`, or any MCP tool via `reactifact.mcp` |
| CrewAI memory | `Context` + `SessionStore`; long-term facts via `recipes.MemoryStore` |
| CrewAI knowledge | `reactifact.knowledge` (`KnowledgePipeline`, `IndexSource`) or `Source`s |
| CrewAI Flow (`@start`, `@listen`, `@router`) | `Pipeline.branch` / `Group` reactions / `recipes.Router`; HITL via `Ask`/`Resume` |
| human input / approval | `PendingQuestion` (`Ask(...)`) + `Resume(...)`; tools with `HITLToolGroup`/`ToolUseHITL` |
| max_iter / max_rpm / guardrails | `Budget(max_runs, max_seconds, max_tool_calls, max_tokens)` + `GuardrailPolicy`, `authz`, `quota`, `retry` |

## Porting recipe

1. **Name the artifacts.** Each task's `expected_output` becomes a pydantic
   model (`Answer`, `Report`, `Decision`) in the `Context`; the crew input is a
   typed seed artifact.
2. **Turn each task into a step.** Its description becomes the step's system/
   user prompt; `context`/`outputs` become typed reads and `produces`; a
   deterministic calculation stays Python code, not the model's arithmetic.
3. **Drop the crew wiring.** No manager loop is required for independent
   tasks: wire `pipeline.on(Input, step)`; use `Join`/`Consume` when one task
   needs several artifacts, and `Pipeline.branch` for explicit routing.
4. **Make re-runs idempotent.** Return `Ensure(...)`/`effects.create_once_from`
   with a stable id so retries refresh rather than duplicate artifacts.
5. **Link provenance.** Return artifacts that `supported_by`/`derived_from`
   their evidence; replay and `context_hash` then make the result auditable.
6. **Add a budget and HITL.** Set `Budget(...)` on the app; model approvals as
   `Ask`/`Resume` or `HITLToolGroup` rather than ad-hoc callbacks.

## Minimal task → agent

```python
from pydantic import BaseModel
from reactifact import RunConfig, RuntimeResources
from reactifact._step import step
from reactifact._pipeline import Pipeline


class Ticket(BaseModel):
    text: str


class Decision(BaseModel):
    verdict: str
    reason: str


@step
async def decide(ticket: Ticket) -> Decision:
    # deterministic policy first; an LLM may phrase the reason separately
    if "refund" in ticket.text.lower():
        return Decision(verdict="approve", reason="refund policy covers this request")
    return Decision(verdict="escalate", reason="needs a human check")


pipeline = Pipeline(seed_type=Ticket, answer_type=Decision, name="support")
pipeline.on(Ticket, decide, name="decide")
app = pipeline.to_application(config=RunConfig(resources=RuntimeResources()))

result = app.run(Ticket(text="I need a refund"))
decision = result.latest(Decision)
assert decision is not None and decision.data.verdict == "approve"
```

For an LLM task, replace the deterministic step with `recipes.llm_step` (or a
hand-written `@step` calling `structured_llm`); for tools use `ToolUseGroup`/
`ToolUseHITL`; for sessions use `app.chat(store=...)`.

## Coexist with an existing CrewAI app

Do not rewrite the whole crew at once. Expose a reactifact step or application
as an MCP tool (`create_mcp_server([app.as_tool()], name="my-app")`) and call
it from a CrewAI tool, or call CrewAI tools through an MCP server inside a
reactifact `Tool`; keep CrewAI for orchestration where it works and move the
calculation, provenance and audit-critical steps first. The migration is
incremental: one typed boundary at a time.

## Where to look

- `docs/en/comparison.md`, `docs/en/migrating.md` — trade-offs and the general
  migration path.
- `docs/en/recipes.md` — `llm_step`, `add_search_sources`, `add_materialize_doc`,
  `Router`, `ReflectionLoop`, `MemoryStore`.
- `docs/en/durability.md` — sessions, outbox and deadlines.
- `examples/crew/` — a runnable CrewAI-style support crew port.
