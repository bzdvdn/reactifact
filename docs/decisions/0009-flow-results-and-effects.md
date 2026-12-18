# ADR-0009: Flow nodes return typed results; `Effects` is the escape hatch

- **Status:** Accepted
- **Date:** 2026-12-18
- **Supersedes:** ADR-0004
- **Related:** ADR-0007, ADR-0008, `docs/en/effects.md`

## Context

Every unit of work in reactifact produces a change set that the runtime compiles
into one atomic `Patch`. The old `Ensure`/`Emit`/`Edit`/`Drop`/`Relate`
instruction helpers and the `Step` class API were removed with the legacy layer.
What remains is simpler and more Pythonic: a node returns a typed value and the
runtime derives the patch.

## Decision

`Flow.node` results are ordinary typed Python values:

- a Pydantic model → create (or stable-id create/refresh);
- `Artifact[T]` / `Linked[...]` → create with explicit id and/or provenance links;
- `Updated[T]` / `Deleted[T]` → optimistic update or delete + `Deletion` marker;
- `Human[T]` → `PendingQuestion` for resumable HITL;
- `Outbox[T]` → `PendingAction` for post-commit dispatch;
- a list/tuple of results or `None` (no write).

The runtime validates, commits all returned changes in one atomic patch per
node, and applies provenance defaults from bound inputs. `Effects` (injected in
a node when needed) remains the low-level escape hatch for batched, conditional
or handle-dependent writes; it compiles to the same `Patch` pipeline.

## Consequences

- Node bodies stay small, typed and testable as pure transformations.
- Stable ids, provenance, HITL and outbox are first-class return values.
- `Effects` docs remain an advanced path, not the ordinary authoring style.
- The compiler owns update/delete validation and provenance, so contracts and
  traces agree with what actually ran.
- Legacy `Ensure`/`Emit` instructions remain only as historical ADR context;
  new code returns models or current result primitives.

## Alternatives considered

- **Require `effects: Effects` in every node.** Rejected: noisy signature and
  imperative code for simple transformations; kept as escape hatch.
- **Return arbitrary dicts / mutating shared state.** Rejected: loses schema
  validation, provenance and deterministic replay.
