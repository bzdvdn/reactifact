# Roadmap

reactifact is pre-1.0 with one maintainer. This page is the honest current state
of “what’s next” — not a wishlist. Released changes live in
[CHANGELOG.md](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

_Last reviewed: 2026-12-23 (0.46.0)._

## Now

- **Typed Flow graph is the public model.** `Flow`/`FlowStage`/`Stage`,
  native compiled scheduler, lifecycle ports, event-aware contracts, resumable
  HITL/outbox, provenance, branching/merge and deterministic replay are the
  runtime. The legacy `Pipeline`/`BaseNode`/`Step`/`Group` authoring layer is
  removed from `reactifact/`.
- **Keep the public story and docs in sync.** README, concepts/why/comparison,
  this roadmap, `docs/constitution.md`, `docs/decisions/`, API/reference pages,
  recipes/providers/MCP/testing docs, and the packaged Agent Skills describe the
  same typed Flow graph, tool loops, scenarios/evals, traces and replay. The
  0.46 migration guide covers the two breaking changes; older guides stay as
  historical reference.
- **Typed-Flow surface stays stable before 1.0.** Keep `Flow`/`FlowStage` names
  and semantics stable and keep recipes accepting `Flow | FlowStage`. New
  capabilities should arrive as additive options/subclasses (`ToolLoop` hooks,
  recipes, providers) rather than a parallel agent façade.
- **Trace & contracts UX as first-class surfaces.** Trace spans carry stages,
  step runs, typed outputs/writes, tool-policy decisions and nested knowledge
  operations; the trace dashboard has compact run stat tiles, usage/error
  rollups and filters, HITL inbox/linking, artifact history (collapsed card +
  history modal), run comparison, bulk export/delete and lean session timelines.
  The contracts page stays dark-first with node/stage metadata; further polish
  remains additive.
- **Tool-loop and provider surface completed in 0.44–0.46.** The core has the
  class-first `ToolLoop` with typed `ToolLoopEvent`s (streaming deltas,
  reasoning, observations folded, final answer), compact model-facing
  `ToolOutput`/`ObservationStore` recipes, deferred tool groups and catalogs,
  visibility/concurrency metadata, declarative `ToolPolicy` with audit
  decisions, and native tool calling across OpenAI-compatible, Anthropic and
  Gemini providers (with reasoning kept separate and native structured output).
- **Keep the example set small and real.** Flagship walkthroughs remain
  `examples/support` (typed Flow, tools, HITL, trace) and
  `examples/fintech_audit` (computed answer, citations, replay). Other examples
  stay reference demos rather than a maintained catalogue.
- **MCP/A2A/durability hardening.** The MCP client has a persistent `MCPClient`
  lifecycle (cached/refreshable tools, reconnect `attach`, namespacing,
  resources/prompts); A2A and A2A/MCP routers stay covered by protocol fixtures;
  PostgreSQL stores default to the `reactifact` schema with a legacy-table
  guard and migration note. Keep crash-resume storage and fixtures current as
  the Flow runtime evolves.

## Next

- **Next additive line (0.47+) before 1.0.** 0.44 shipped the tool catalog and
  lazy loading; 0.45 shipped streaming native tool calls and the class-first
  `ToolLoop`; 0.46 shipped provider parity (Anthropic/Gemini native tools,
  reasoning, structured output), typed loop events, the `ObservationStore`
  recipe, trace-to-test scenarios, MCP client lifecycle, `ToolPolicy` and the
  PostgreSQL `reactifact` schema default. Next focus is optional token-aware
  context budgeting/compaction, bridging `ToolPolicy` approval decisions into
  HITL flows, shared storage/pool lifecycle, catalog/concurrency polish,
  trace-to-test ergonomics and further trace UX. Durable execution and a
  distributed runner are deferred to a later release (post-1.0 or a separate
  optional package). After 0.46's two documented breaking changes, the aim is
  additive work before 1.0; any unavoidable breaking change gets a migration
  guide and CHANGELOG entry.
- **Source/connector breadth.** More `Source`/`Connector` implementations are
  planned, not shipped yet — direct API, keyword and SQL sources should be added
  when real examples need them, without changing the small `Source` protocol.
- **1.0 API freeze.** Commit to SemVer 1.x with three tiers:
  - **Core** (frozen hardest): `Context`, `Artifact`, `Flow`, `FlowStage`,
    `Stage`, `NodeHandle`, `Port`, `Effects`, `Patch`, `Application`,
    `RuntimeResources`, `Source`, `Tool`, `Injected`/`Unscoped`, `Patch`
    operations, provenance, HITL/outbox, `RunConfig`/`Budget`. Config surface
    on core objects (`context_builder`, `verification_threshold`) is core too.
  - **In the box** (stable, evolves faster): `ScenarioLab`/golden/pytest
    plugin, `Tracer`/`TraceStore`/dashboard/exporters, providers, recipes,
    eval/datasets/judges, knowledge ingestion/retrieval, masking, guardrails,
    authz/quota, MCP, A2A, web/chat adapters, `ToolLoop`/`ToolPolicy`.
  - **Recipes** (`reactifact.recipes`): explicitly the fastest-growing layer
    post-1.0; new builders/options must remain additive.
- **Post-1.0 additive work:** richer contract/trace export formats, optional
  deployment adapters, and deeper stage/visual grouping options once the core
  graph surface is frozen.

## Non-goals (for now)

- **No managed hosting / SaaS platform.** reactifact is a library; there is no
  hosted execution or non-engineer UI platform planned.
- **No large pre-built agent/tool marketplace.** `Source` and MCP abstractions
  stay small and composable.
- **No `Agent` façade** layered over `Flow`/`create_tool_agent`/`ToolLoop`; the
  named primitives are the public surface.
- **No distributed worker-pool runtime before 1.0.** The contract is
  single-process with durable sessions and an optional outbox dispatcher;
  scale-out and durable execution belong in a later release or separate
  optional package.
- **No revival of the legacy authoring layer.** Do not reintroduce
  `Pipeline`/`BaseNode`/`Step`/`Group` compatibility into core. Compatibility
  lives only in migration guides and historical fixtures.

## Contributing to the direction

Roadmap changes and feature discussion happen in
[GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions), not
silently in code. If something here looks wrong or missing, open one.
