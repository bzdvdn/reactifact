# Architecture decisions

Short records for the choices that shape reactifact's public model. They explain
**why** the framework looks the way it does; the API reference explains **what**
to call.

_Last reviewed: 2026-12-03._

| ADR | Status | Decision |
| --- | --- | --- |
| [0001](0001-derived-graph.md) | Accepted | The execution graph is derived from typed artifacts |
| [0002](0002-agent-owns-wake-contract.md) | Accepted | `Agent` owns the wake contract |
| [0003](0003-select-vs-consume.md) | Accepted | `Select` chooses reads; `Consume` chooses wake-ups |
| [0004](0004-return-style-first.md) | Accepted | Return-style instructions first, `Effects` as an escape hatch |
| [0005](0005-single-process-boundary.md) | Accepted | The runtime is single-process, not a distributed queue |
| [0006](0006-canonical-select.md) | Accepted | One canonical `Select` surface and `Select.by_fields` |

## Format

Each record is deliberately short:

```text
Status: proposed | accepted | superseded
Date:
Context:
Decision:
Consequences:
Alternatives considered:
```

A decision is recorded when it is architectural, expensive to reverse, or likely
to be questioned by a future contributor. Release mechanics, bug fixes and
routine API additions belong in `CHANGELOG.md`, not here.

If a decision changes, add a new ADR that supersedes the old one instead of
rewriting history. Link both records from the table above.
