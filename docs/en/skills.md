# Agent skills

reactifact ships **Agent Skills** — `SKILL.md` files that coding agents
(Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, …) load on demand to
write reactifact code the way it is meant to be written. They live inside the
package (`reactifact/skills/`), so the skills you install always match the
version of reactifact you have.

This matters more here than for a typical library: reactifact's paradigm
(artifacts, Flow nodes/ports/recipes, effects, provenance) is unlike mutation-style agent
frameworks, and a model trained on those will otherwise write stateful,
imperative code that fights the runtime. The skills encode the mental model and
the failure modes — and every runnable code block in a `SKILL.md` is executed
in CI, so the core examples cannot silently rot.

**The installed skill is the canonical API surface.** If an agent is about to
read `reactifact` sources or invent a helper, it should read the skill first:
it is versioned with the package and states what exists, what is deprecated and
which forms were removed. A symbol the skill does not mention is either
internal or from another version — check `reactifact.__version__` instead of
guessing.

## Install

```bash
python -m reactifact skills list                      # what is available
python -m reactifact skills install                    # -> .agents/skills/
python -m reactifact skills install --target both      # .agents + .claude
python -m reactifact skills install --target opencode  # .opencode/skills/
python -m reactifact skills install --target auto      # existing skills dirs
python -m reactifact skills install reactifact-agents  # one skill
python -m reactifact skills show reactifact            # print a SKILL.md
```

`.agents/skills/` is the format Codex, Cursor, Gemini CLI, Copilot and OpenCode
read; Claude Code also reads `.claude/skills/`, and OpenCode projects can use
`.opencode/skills/`. `--target auto` installs into whichever of those already
exists (falling back to `.agents/skills/`). Commit the installed folder so your
whole team gets the same guidance.

## The skills

| Skill | Use it for |
| --- | --- |
| `reactifact` | The entry point: the mental model, the three invariants, the working loop (design → implement → wire → test → evaluate), `flow.wiring()` inspection, the CI gates, a routing table, and the top mistakes. Read this first. |
| `reactifact-agents` | Authoring agents and steps deeply: `scope=`/`Unscoped`, `Select` inputs and `Consume` wake-ups, lifecycle forms, side-effect-only steps, every effect, ids/idempotency, provenance, scheduling, and when the low-level API is justified. |
| `reactifact-llm` | LLM steps: providers (including native tool calling/reasoning for Anthropic and Gemini), structured output into typed artifacts, `create_tool_agent`/HITL, `ToolLoop` typed events, `ToolPolicy`, token-aware context/history compaction, `ObservationStore`, `ToolPacing`, `@tool`, prompts, and token/cost budgets. |
| `reactifact-rag` | Query-time retrieval: sources (filesystem, CSV, JSON, SQLite, web), `add_search_sources`, `add_materialize_doc`, citations, `TurnContext`, and recipes (router, plan-execute, reflection, token/count memory). Uses `IndexSource`; for corpus ingestion see `reactifact-knowledge`. |
| `reactifact-knowledge` | Ingestion and operations: `KnowledgePipeline`, connectors (S3/GCS/Azure/GitLab/Confluence/InMemory), extractors (PDF/DOCX/XLSX/PPTX/XML), chunking, embedders, indexes, incremental `DocStore`, full-text archive, offload, ACL/hybrid retrieval, `run_specs_sync`/ledger/CLI and the `/knowledge` page. |
| `reactifact-testing` | Deterministic tests with `ScenarioLab`: assertions, fault injection, record/replay, golden snapshots, trace-to-test `TraceScenario` (seed filters/redaction/`written_types`), the pytest plugin and the `scenario` CLI. |
| `reactifact-eval` | Quality measurement over a dataset: multi-level metrics, typed trajectory matching, LLM-as-judge, and the CI gate. |
| `reactifact-observability` | Traces and `TraceStore`/`PostgresStore` (default `reactifact` schema, shared `PostgresPool`), live SSE updates, multi-run compare/grouping, `create_observability_router` composition, attestation/warehouse adapters, reasoning/tool-policy decisions, Prometheus metrics, sessions/durability, deterministic replay and branching, the graph/trace CLI (`--wiring`, `--dsn`, `--scope`) and wiring overlays. |
| `reactifact-from-langchain` | Porting LangChain/LangGraph code: the concept map and a step-by-step migration recipe. |
| `reactifact-from-crewai` | Porting CrewAI crews/flows or coexisting via MCP: concept map, migration recipe and runnable example. |

## If an agent ignores the skills

1. Check the folder exists in the project the agent opened — `skills install`
   without `--target both` writes only `.agents/skills/`, and a Claude Code
   session reads `.claude/skills/` (`.opencode/skills/` for OpenCode).
2. Restart the session after installing; most agents scan skill directories at
   startup.
3. Point at the entry skill explicitly in the task: "use the `reactifact`
   skill". The frontmatter `description` is the trigger — it names wiring,
   contracts, `Flow` ports/wiring, CI gates and the other symptoms that otherwise
   send an agent to the sources.
4. Keep the installed copy in version control; a stale copy describes an older
   API and is worse than none.

## Structure

Each skill is `reactifact/skills/<name>/SKILL.md` with YAML frontmatter
(`name`, `description`) followed by the workflow; larger lookup material lives
in the skill's `references/` folder and is read only when needed. A fenced
```` ```python ```` block in a `SKILL.md` runs in CI unless it begins with a
`# not-run` (illustrative fragments), so those examples stay valid against the
current API.
