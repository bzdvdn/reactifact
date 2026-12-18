# ADR-0008: Nodes own typed ports; stages group nodes

- **Status:** Accepted
- **Date:** 2026-12-18
- **Supersedes:** ADR-0002, ADR-0003, ADR-0006
- **Related:** ADR-0007, ADR-0009

## Context

The old split between `Agent`, `Step`, `Binding`, `Select`, `Read`, `Consume`
and `Pipeline` grew several overlapping ways to describe how a node receives
artifacts and when it runs. In practice the authoring unit is smaller and more
direct: one typed callable, its annotated inputs/outputs, and an explicit port
graph.

The native runtime still needs low-level scheduling specs (`Consume`,
`CorrelatedConsume`, `Selector`) internally, and diagnostics still talk about
span steps, but those are execution details rather than the recommended
authoring API.

## Decision

1. **Node inputs are typed parameters and explicit port bindings.** A `Flow.node`
   callable declares typed inputs (`T`, `Artifact[T]`, collections, optional
   values, injected resources) and returns typed results. `inputs={...}` binds
   ports/handles explicitly; `flow.connect`/`node.in_(...)` fills a missing
   binding. Ports carry lifecycle event selection and optional predicates.
2. **Wake contracts belong to the bound port graph.** A node wakes when any of
   its bound trigger ports matches an event; read-only ports (`.readonly()`)
   provide input without causing a run. `any_of`/`join`/`node.case` express
   alternatives, correlated barriers and branches. `Consume` remains available
   as a low-level runtime spec but is not the primary authoring surface.
3. **Stages group nodes into ordered execution phases.** `with flow.stage(name,
   wake=..., reopen=...) as s:` returns a `FlowStage` builder. Nodes are
   declared through `s.node(...)` (or recipes receive `s`), compile into
   `Stage` objects and use `StagedSchedule`. A flow with stages requires every
   node to be in a stage; flat and staged flows cannot be mixed.
4. `Flow.input`/`Flow.watch` declare graph inputs/watch ports; `flow.output`
   marks terminal outputs. `Unscoped()` marks a node parameter that reads
   across correlation scopes.

## Consequences

- One clear authoring story: nodes, ports, stages, typed results/resources.
- Recipes accept `Flow | FlowStage`, so the same builder works in a flat Flow
  or inside a stage.
- Old `Agent`/`Step`/`Select`/`Binding` ADRs are historical and superseded.
- Static validation must understand typed ports, lifecycle events and stage
  barriers; it has no dependency on legacy `Step` classes.
- Multi-node execution groups from the legacy `Group` model are intentionally
  not reintroduced; a stage groups nodes while each node remains its own
  scheduling unit and span.

## Alternatives considered

- **Keep `Agent`/`Step` and add `Flow` as a thin alias.** Rejected: two
  authoring vocabularies and two validation models.
- **Make `Flow.node` implicit-wake with no explicit inputs.** Rejected: typed
  port wiring is needed for static contracts, lifecycle control and multiple
  sources of the same type.
- **Let `with flow.stage(...)` mutate a global "current stage".** Rejected:
  explicit `FlowStage` handles keep composition and recipe passing typed and
  predictable.
