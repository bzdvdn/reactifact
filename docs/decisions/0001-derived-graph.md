# ADR-0001: The execution graph is derived from typed artifacts


> Historical decision record — superseded by the ADRs linked above. The current model is the typed `Flow` graph and native compiled scheduler.

- **Status:** Superseded by ADR-0007
- **Date:** 2026-12-03
- **Related:** `docs/en/concepts.md`, `docs/en/why-reactifact.md`

## Context

A graph-first framework asks the author to declare a state schema, nodes,
transitions and an entry point. That is a good contract when the path is known:
`extract → validate → answer` is a graph, and drawing it is cheaper than
pretending it is not.

Open-ended agent work is different. One request may need a CSV and a policy
document; the next may need a web page and a verification step. The set of
capabilities is stable, but the subset and order are not known until the request
arrives. Encoding every path as edges turns the graph into a map of guesses, and
every new capability edits the map.

## Decision

reactifact stores state as typed, versioned artifacts in a `Context`. Authors
declare:

- which artifact types exist;
- which events an `Agent` consumes;
- which event a `Step` handles;
- what each step reads and produces.

There is no central graph object to maintain. The runtime matches committed
artifact events to wake contracts, runs the matching steps, compiles their
effects into one atomic `Patch`, and repeats until no step can run. A stage
(`pipeline.stage(...)`) is an optional quiescence barrier, not an edge.

The graph still exists. It is materialized per run from the types and contracts,
and it becomes visible in traces and provenance.

## Consequences

- Adding a capability means adding a type/step/agent, not rewiring every path.
- The execution order is a consequence of state, so it can differ per request.
- Traces and provenance describe the actual run rather than a declared diagram.
- Contracts and traces become the debugging surface; a visual graph alone is not
  enough.
- Cycles must be bounded with a `Budget` and declared with `allow_cycles` when
  expected.
- For a fixed `A → B → C` workflow, a plain function or an explicit graph remains
  a better fit.

## Alternatives considered

- **A central `StateGraph`.** Rejected as the primary authoring model because the
  graph is a prediction about every future request, and dynamic subsets force
  constant rewiring.
- **A command router.** Rejected because `Command(goto=...)` moves control flow
  out of state and creates a second thing to keep in sync with artifacts.
- **A task queue as the model.** Rejected because task graphs describe declared
  steps, not arbitrary current state; a queue is an implementation detail, not
  the programming model.
