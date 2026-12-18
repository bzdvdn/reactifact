# ADR-0003: `Select` chooses reads; `Consume` chooses wake-ups


> Historical decision record — superseded by the ADRs linked above. The current model is the typed `Flow` graph and native compiled scheduler.

- **Status:** Superseded by ADR-0008
- **Date:** 2026-12-03
- **Related:** ADR-0002, `docs/en/migration-0.33.md`

## Context

An agent application has two different questions:

1. **When should this group run?** That is scheduling.
2. **Which artifact should this parameter receive once it runs?** That is input
   selection.

The old `Read`/`ReadSpec` surface blurred them. A step could appear to wake on a
type because it read that type, and filters could silently become scheduling
conditions. The result was hard to reason about: changing a read could change
when work happened.

## Decision

The wake contract and read selection are separate:

- `Agent.consumes` decides when the group wakes.
- `Step.on` narrows which events a step within that group handles.
- Typed parameters are reads once the step runs.
- `Select` metadata in `Annotated[...]` chooses which artifact of a type a
  parameter receives.

`Select` never wakes an agent by itself. `Select[T]` binds a type for a
standalone `Step.on` filter. Lifecycle and content conditions (`on_create`,
`on_update`, `after_delete`, `by_status`, `by_field`, `where`) are declarative.
`Join(...)` is the AND across artifact types sharing a correlation key.

## Consequences

- Scheduling is visible in one place: the agent's `consumes`.
- A step can read an artifact without becoming a reaction to it.
- Contracts can show `on` separately from reads.
- `Select` is not an optionality flag; `T | None` is.
- A bare `Select.by_field(...)` cannot be used as `Step.on` because it has no
  type; use `Select[T]...`.
- Legacy `Read`/`ReadSpec` imports fail; 0.33 provides `Select`/`SelectSpec`.

## Alternatives considered

- **One `Read` contract for both scheduling and reading.** Rejected because it
  makes a read change into a scheduling change and hides the group's wake set.
- **Derive the reaction from the first typed parameter.** Rejected because
  parameter order is not a scheduling policy.
- **Only `Consume` and no `Step.on`.** Rejected because a group may contain
  several steps that react to different subsets of its wake events.
