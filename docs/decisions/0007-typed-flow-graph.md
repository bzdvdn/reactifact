# ADR-0007: `Flow` is the typed graph surface

- **Status:** Accepted
- **Date:** 2026-12-18
- **Supersedes:** ADR-0001
- **Related:** `docs/en/concepts.md`, `docs/en/api.md`, `docs/en/comparison.md`

## Context

Early versions described the runtime as avoiding graphs altogether: work was
mounted as `Step`s inside `Agent` groups, inputs were selected by `Select` /
`Consume` specs, and a `Pipeline` was mostly a container for those groups.

That framing hid the actual model. A reactifact application *is* a graph, but a
different kind than an imperative orchestration graph:

- vertices are typed Python nodes (`Flow.node`), grouped into ordered execution
  stages (`Flow.stage`);
- edges are typed artifact ports with lifecycle events (`created`, `updated`,
  `changed`, `deleted`) plus explicit fan-in (`any_of`, `join`) and cases;
- the state is still a versioned `Context` of typed artifacts, not a mutable
  shared `TypedDict`.

The graph-first/derived-graph distinction was also confusing against mature
imperative frameworks such as LangGraph: both have nodes and edges, while the
useful difference is what carries the edge contract and where execution state,
provenance and replay live.

## Decision

`Flow` is the single public authoring object and the typed graph definition.
The runtime contracts are:

1. A `Flow` declares typed inputs, typed nodes and outputs. `Flow.node` accepts
   sync/async typed callables; return annotations determine produced artifact
   types.
2. Edges are typed ports. Lifecycle ports and predicates, `any_of`, correlated
   `join` and `node.case` express branching/fan-in without imperative
   `Command(goto=...)` routing.
3. `Flow.stage(...)` is an explicit ordering/grouping layer compiled to the
   runtime `Stage`/`StagedSchedule`. Stages are execution barriers (with
   `reopen`/`wake` modes), not a second hidden graph.
4. The runtime derives dispatch from which typed artifacts exist and which
   lifecycle events were emitted, while keeping the declared graph statically
   inspectable and validated (`flow.validate()`, `flow.describe()`,
   `flow.wiring()`).
5. `Flow` compiles to an immutable `CompiledFlow` snapshot; `Application` wraps
   that snapshot with `RunConfig`, resources and transports. No legacy
   `Pipeline`/`BaseNode`/`Step` authoring layer remains in `reactifact`.

## Consequences

- The documentation describes a **typed Flow graph** rather than "no graph".
- `Flow`, `FlowStage`, `NodeHandle`, `Port`, lifecycle selectors, `Stage`, and
  `CompiledFlow` are the surface to document and freeze before 1.0.
- Static validation and wiring/contract reports are first-class parts of the
  graph definition, not an external diagram.
- Any future graph feature (e.g. richer stage visualization or multi-node
  groups) must fit the typed artifact/port model rather than reintroducing
  imperative control-flow objects.

## Alternatives considered

- **Keep a flat reactive-group model with no `Flow` graph object.** Rejected:
  it makes the public model smaller than the actual scheduler and loses typed
  wiring/validation/inspection.
- **Adopt an imperative graph with mutable state and `goto` edges.** Rejected:
  it discards the artifact-state scheduling, provenance, replay and typed
  edge contracts that are the reason for reactifact.
