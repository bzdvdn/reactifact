# ADR-0002: `Agent` owns the wake contract


> Historical decision record — superseded by the ADRs linked above. The current model is the typed `Flow` graph and native compiled scheduler.

- **Status:** Superseded by ADR-0008
- **Date:** 2026-12-03
- **Related:** ADR-0003, `docs/en/migration-0.33.md`

## Context

Earlier releases separated the work from the wake contract: an `Agent` held the
steps, while a `Binding` held `consumes`. That split made the scheduling unit
different from the unit people wrote and mounted. It also created two names for
one concept in docs, traces and tests, and `pipeline.bind` had to invent a
binding before a pipeline was useful.

At the same time, a step had several ways to declare its inputs (`needs`,
`reads`, constructor arguments, annotations). The wake contract and the read
contract could drift apart.

## Decision

`Agent` is the single authoring unit. It owns:

- the ordered steps;
- the `consumes` wake contract;
- retry, timeout, fallback, priority, concurrency and capabilities.

A step declares its inputs as typed parameters and its output with a return
annotation, `produces=`, or a return-style instruction. `Step.on` narrows which
events the step handles inside the agent's wake set.

`Pipeline.agent(...)` creates an agent; `Pipeline.mount(...)` adds an existing
one. `pipeline.bind` and `Binding` are gone. Mounting a prebuilt
`Agent(steps=...)` without `consumes` is an error in pipeline authoring; the
low-level `Runtime(steps=...)` constructor may still derive triggers.

## Consequences

- One object to write, mount, trace and document.
- The wake contract is explicit at the pipeline boundary, where it matters.
- Typed parameters can be reused by several agents without carrying a second
  input list.
- The migration is breaking for code that imports `Binding` or calls
  `pipeline.bind`; the 0.33 guide covers the mechanical rewrite.
- `Step.on` and `Agent.consumes` must stay distinct in docs: one narrows a step,
  the other wakes a group.

## Alternatives considered

- **Keep `Agent` + `Binding`.** Rejected because it duplicates the unit of work
  and makes traces/reports disagree with the code people write.
- **Put `consumes` on `Step`.** Rejected because several steps often share one
  wake contract and one policy; a group-level contract is the useful unit.
- **Derive `consumes` from typed inputs.** Rejected as the default for
  pipelines: it makes a missing wake contract invisible and couples scheduling
  to whichever parameter happens to be first.
