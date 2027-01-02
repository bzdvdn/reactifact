# Architecture decisions

Short records for the choices that shape reactifact's public model. They explain
**why** the framework looks the way it does; the API reference explains **what**
to call.

_Last reviewed: 2027-01-02._

| ADR | Status | Decision |
| --- | --- | --- |
| [0001](0001-derived-graph.md) | Superseded by 0007 | The execution graph is derived from typed artifacts |
| [0002](0002-agent-owns-wake-contract.md) | Superseded by 0008 | `Agent` owns the wake contract |
| [0003](0003-select-vs-consume.md) | Superseded by 0008 | `Select` chooses reads; `Consume` chooses wake-ups |
| [0004](0004-return-style-first.md) | Superseded by 0009 | Return-style instructions first, `Effects` as an escape hatch |
| [0005](0005-single-process-boundary.md) | Accepted | The runtime is single-process, not a distributed queue |
| [0006](0006-canonical-select.md) | Superseded by 0008 | One canonical `Select` surface and `Select.by_fields` |
| [0007](0007-typed-flow-graph.md) | Accepted | `Flow` is the typed graph surface; runtime derives dispatch from artifact state |
| [0008](0008-flow-nodes-ports-and-stages.md) | Accepted | Nodes own typed ports and wake contracts; `FlowStage` groups nodes into execution stages |
| [0009](0009-flow-results-and-effects.md) | Accepted | Flow nodes return typed results by default; `Effects` remains the low-level escape hatch |
| [0010](0010-outbox-outcomes.md) | Accepted | Outbox outcomes distinguish delivered, proven failure and unknown external effects; unknown is reconciled explicitly |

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
