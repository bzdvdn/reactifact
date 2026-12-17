# crew — a CrewAI-style support crew on typed reactifact pipelines

A small, runnable port of the CrewAI shape (`Agent`/`Task`/`Crew` → sequential
policy check, decision, reply). The point is the model: each task's output is a
typed artifact (`PolicyCheck`, `Decision`, `Reply`) in one `Context`, and the
crew is a normal `Pipeline` of reactive steps — deterministic policy first,
optional LLM for phrasing.

| CrewAI | Here |
| --- | --- |
| `Agent(role="policy analyst", ...)` + `Task` | `@step check_policy(Ticket) -> PolicyCheck` |
| `Agent(role="decision maker", ...)` + `Task` | `@step decide(PolicyCheck) -> Decision` |
| `Agent(role="support writer", ...)` + `Task` | `@step draft_reply(Decision, Ticket, llm) -> Reply` |
| `Crew(process=Process.sequential).kickoff()` | `PIPELINE` + `Application.run(Ticket(...))` |
| no provider | `llm_reply` returns `None` → deterministic fallback reply, never a fake answer |

Run it offline (no API key):

```bash
.venv/bin/python -m examples.crew.main
```

Set a provider (`OPENROUTER_API_KEY`, or `OPENAI_BASE_URL` + `OPENAI_API_KEY`)
to let `draft_reply` phrase the message with an LLM; the decision itself stays
deterministic and auditable. For the wider mapping — tools, memory, flows,
HITL approvals, `Crew` MCP coexistence — see the `reactifact-from-crewai`
skill and `docs/en/migrating.md`.
