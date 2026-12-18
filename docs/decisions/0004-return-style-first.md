# ADR-0004: Return-style instructions first, `Effects` as an escape hatch


> Historical decision record — superseded by the ADRs linked above. The current model is the typed `Flow` graph and native compiled scheduler.

- **Status:** Superseded by ADR-0009
- **Date:** 2026-12-03
- **Related:** `docs/en/effects.md`

## Context

Every step change is compiled into one atomic `Patch`, so the framework must
offer a way to create, update, delete and link artifacts. The low-level
`Effects` object works, but forcing every step to accept `effects: Effects`
makes short transformations noisy:

```python
handle = effects.create_once_from(question, Answer(text=...))
handle.link("supported_by", evidence)
```

The common cases are "create this with a stable id", "create once", "refresh",
"link" and "delete". They do not need a mutable handle or a batch API.

## Decision

For the common case, a step returns a declarative instruction:

- `Ensure` — idempotent create, by `id=` or `source=`;
- `Emit` — create or refresh (upsert);
- `Edit` — patch fields;
- `Drop` — delete;
- `Relate` — create a provenance edge.

The runtime compiles the instruction into the same atomic patch. `Ensure` with
`source=<artifact>` is the return-style equivalent of
`effects.create_once_from(...)`; links are applied only when the artifact is
actually created.

`Effects` remains available when a step needs a handle before commit, a batch of
conditional writes, or a write whose target is computed at runtime.

## Consequences

- Short steps read like domain transformations, not effect plumbing.
- Stable ids and provenance no longer require a manual `f"answer:{id}"` string.
- The common case has no `effects` parameter, so the signature stays small.
- `Ensure` needs an `Artifact`, `Handle` or id string, not a raw pydantic model;
  using a model as `source` is a `TypeError`/`AttributeError` trap worth
  documenting.
- A step that needs to branch on whether the create happened still needs
  `Effects`.

## Alternatives considered

- **Always inject `Effects`.** Rejected as the default because it dominates the
  signature and hides the intent behind imperative calls.
- **Only allow returning models.** Rejected because it cannot express stable
  ids, upserts, deletes or links.
- **Implicit magic based on parameter names.** Rejected because it makes the
  write contract invisible.
