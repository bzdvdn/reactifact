# Roadmap

reactifact is pre-1.0 with one maintainer. This page is the honest current state
of “what’s next” — not a wishlist. Released changes live in
[CHANGELOG.md](https://github.com/bzdvdn/reactifact/blob/master/CHANGELOG.md).

_Last reviewed: 2026-12-21._

## Now

- **Typed Flow graph is the public model.** `Flow`/`FlowStage`/`Stage`,
  native compiled scheduler, lifecycle ports, event-aware contracts, resumable
  HITL/outbox, provenance, branching/merge and deterministic replay are the
  runtime. The legacy `Pipeline`/`BaseNode`/`Step`/`Group` authoring layer is
  removed from `reactifact/`.
- **Align the public storytelling and docs with the typed graph.** README,
  concepts/why/comparison, this roadmap, `docs/constitution.md`,
  `docs/decisions/` and the generated reference are being kept in sync with the
  typed Flow graph: stages, typed artifact edges/ports, provenance, contracts,
  scenarios/evals, traces and replay as the differentiators over imperative
  graph frameworks such as LangGraph.
- **Finish the typed-Flow surface before freezing 1.0.** Keep `Flow`/`FlowStage`
  names and semantics stable, keep recipes accepting `Flow | FlowStage`, and
  document migration from the old `Step`/`Group`/`Pipeline` layer in the next
  migration guide.
- **Trace & contracts UX as first-class surfaces.** Trace spans carry stages,
  step runs, typed outputs/writes and nested knowledge operations; the trace
  dashboard has compact run stat tiles, usage/error rollups and filters,
  HITL inbox/linking, artifact history (collapsed card + history modal), run
  comparison, bulk export/delete and lean session timelines. The contracts page
  stays dark-first with node/stage metadata; further polish remains additive.
- **Tool-loop context hygiene.** `run_tool_loop` / tool agents support compact
  model-facing `ToolOutput` (`llm_text`/`llm_data`/`compact_for_model`),
  per-tool observation caps, observation folding events, deferred tool groups,
  visibility flags and per-tool concurrency metadata.
- **Keep the example set small and real.** Flagship walkthroughs remain
  `examples/support` (typed Flow, tools, HITL, trace) and
  `examples/fintech_audit` (computed answer, citations, replay). Other examples
  stay reference demos rather than a maintained catalogue.
- **MCP/A2A/durability hardening.** Keep protocol coverage and crash-resume
  storage fixtures current as the Flow runtime evolves.

## Next

- **Next additive line (0.44+) before 1.0.** 0.42–0.43 shipped the HITL
  hardening, filterable trace columns, lean trace reads, model-facing tool
  compaction, loop context controls, trace analytics, artifact history, run
  comparison and bulk review ops. Next focus is optional token-aware context
  budgeting/compaction, first-class approval-gate helpers, shared
  storage/pool lifecycle, catalog/concurrency polish and further trace UX.
  No further public breaking changes are planned before 1.0.
- **1.0 API freeze.** Commit to SemVer 1.x with three tiers:
  - **Core** (frozen hardest): `Context`, `Artifact`, `Flow`, `FlowStage`,
    `Stage`, `NodeHandle`, `Port`, `Effects`, `Patch`, `Application`,
    `RuntimeResources`, `Source`, `Tool`, `Injected`/`Unscoped`, `Patch`
    operations, provenance, HITL/outbox, `RunConfig`/`Budget`. Config surface
    on core objects (`context_builder`, `verification_threshold`) is core too.
  - **In the box** (stable, evolves faster): `ScenarioLab`/golden/pytest
    plugin, `Tracer`/`TraceStore`/dashboard/exporters, providers, recipes,
    eval/datasets/judges, knowledge ingestion/retrieval, masking, guardrails,
    authz/quota, MCP, A2A, web/chat adapters.
  - **Recipes** (`reactifact.recipes`): explicitly the fastest-growing layer
    post-1.0; new builders/options must remain additive.
- **Post-1.0 additive work:** more `Source`/`Connector` implementations, richer
  contract/trace export formats, optional deployment adapters, and deeper
  stage/visual grouping options once the core graph surface is frozen.

## Non-goals (for now)

- **No managed hosting / SaaS platform.** reactifact is a library; there is no
  hosted execution or non-engineer UI platform planned.
- **No large pre-built agent/tool marketplace.** `Source` and MCP abstractions
  stay small and composable.
- **No distributed worker-pool runtime before 1.0.** The contract is
  single-process with durable sessions and an optional outbox dispatcher;
  scale-out belongs in a separate optional package.
- **No revival of the legacy authoring layer.** Do not reintroduce
  `Pipeline`/`BaseNode`/`Step`/`Group` compatibility into core. Compatibility
  lives only in migration guides and historical fixtures.

## Contributing to the direction

Roadmap changes and feature discussion happen in
[GitHub Discussions](https://github.com/bzdvdn/reactifact/discussions), not
silently in code. If something here looks wrong or missing, open one.
