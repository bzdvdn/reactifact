# ADR-0006: One canonical Select surface


> Historical decision record — superseded by the ADRs linked above. The current model is the typed `Flow` graph and native compiled scheduler.

- **Status:** Superseded by ADR-0008
- **Date:** 2026-12-04
- **Related:** #6, #9

## Context

`Select` grew several equivalent spellings:

```python
Select.by_field(T, "status", "ready")
Select[T].by_field("status", "ready")
Select(T, condition=...)
Select.when(...)
Select.where(...)
```

They are useful internally, but they make the authoring story ambiguous. The
same condition can be written three ways, and `Select.when`/`Select.where`
overlap enough that users cannot tell which one is canonical.

Multi-field filters currently require manual `Condition.all_of(...)`, which is
verbose for the common "several fields equal / not equal" case.

`Select.idempotent(Key)` also needs a precise meaning on a **reaction**. The
useful shape is "react to `ResearchTurn`, but only while `answer:<query_id>` is
absent"; it should not silently change the reaction type to `Answer`.

## Decision

Adopt one canonical authoring surface:

- In an annotation, the type comes from the annotation:
  `Annotated[Doc, Select.by_field("kind", "policy")]`.
- In a standalone filter such as `Step.on`, the type is explicit:
  `Select[Doc].by_field("kind", "policy")`.
- `Select.by_fields({...})` and `Select[T].by_fields({...})` express a mapping of
  field conditions. A plain value means equality; tuple operators such as
  `("!=", value)`, `("in", [...])` and `("not_in", [...])` extend it.
- `Select.where(...)` remains the explicit compound-`Condition` form.
- `Select.when(...)` and `Select(T, condition=...)` remain low-level forms. They
  are not documented as the canonical authoring style; a deprecation decision
  is deferred to a later release.
- `Select.idempotent(Key)` on a reaction keeps the reaction's artifact type and
  uses the key only as a target-id gate. The key is derived from the triggering
  artifact, not from the target type.
- `Agent.consumes` stays explicit. `Step.on` narrows the reaction; a validation
  warning reports a step type that is not covered by the agent's wake set.

## Consequences

- One form is documented for annotations and one for standalone filters.
- Multi-field conditions no longer require spelling out `Condition.all_of`.
- Contracts can render the same condition text for `by_field`, `by_fields` and
  `where`.
- `when`/`where` overlap is documented honestly instead of hidden.
- `Select.idempotent` becomes usable on a reaction without changing its
  reaction type.
- The change is additive except for possible deprecation warnings in a later
  release.

## Alternatives considered

- **Keep every spelling canonical.** Rejected: the ambiguity is the problem.
- **Use `by_fields` with a bespoke predicate language.** Rejected as too much
  syntax; the tuple operator set should stay small and map to `Condition`.
- **Infer `Agent.consumes` from `Step.on`.** Rejected because the wake contract
  belongs to the group and should stay explicit (see ADR-0002).
- **Make `Select.idempotent` trigger on the target type.** Rejected because it
  changes what the step reacts to; the target id is a gate, not the reaction.
