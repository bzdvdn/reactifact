# ADR-0005: The runtime is single-process, not a distributed queue

- **Status:** Accepted
- **Date:** 2026-12-03
- **Related:** `docs/en/comparison.md`, `docs/roadmap.md`

## Context

Agents often look like background jobs: work appears, a worker picks it up, a
retry runs, a lease expires. It is tempting to treat the reactive runtime as a
queue and promise delivery semantics, leases, acknowledgements and distributed
locks.

That would change the product. A queue has different failure modes, different
debugging tools and a much larger operational surface. reactifact's value is a
small local runtime with typed state, provenance, deterministic replay and no
managed infrastructure.

## Decision

reactifact is a **library with a single-process runtime**:

- one `Application` drives one local runtime;
- a run is a fixpoint over the current `Context`;
- persistence is an explicit store/session choice, not a broker;
- deployments that need horizontal work distribution put their own queue or
  scheduler around the app;
- `Chat`, HTTP, daemon and MCP are adapters, not a distributed control plane.

The framework does not promise exactly-once delivery, leases, distributed locks
or cross-worker scheduling.

## Consequences

- Local runs are deterministic and easy to replay.
- The dependency surface stays small (`pydantic`, `httpx`, `python-dotenv`).
- Scaling out means running multiple app processes with shared storage and an
  external work distributor, not turning on a hidden cluster mode.
- Docs and examples must say this plainly; "agent framework" does not imply
  "workflow engine".
- A future distributed adapter can exist without changing the core model.

## Alternatives considered

- **Built-in Celery/queue backend.** Rejected because it couples the authoring
  model to delivery semantics and makes the core much harder to reason about.
- **A managed execution platform.** Rejected as a non-goal; reactifact is a
  library, not a hosted service.
- **Pretend the in-process scheduler is a queue.** Rejected because it would
  create false guarantees around retries and exactly-once execution.
