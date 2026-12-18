# Ports and selection reference

In typed Flow, wiring and reading are separate:

- a **`Port`** is both an edge and a wake contract: it decides *when* a node
  runs and how events are correlated/filtered;
- a **node parameter** with a typed annotation decides *what* the node body
  receives once it runs.

Ports are obtained from `flow.input(Model)` or from a node handle
(`node.created` / `node.updated` / `node.changed` / `node.deleted`) or
`node.case(Model)` for a union result.

## Port lifecycle and combinators

| Form | Meaning |
| --- | --- |
| `port` / `port.created` | wake on newly created artifacts (default) |
| `port.updated` | wake on updates/refreshes |
| `port.changed` | wake on created + updated |
| `port.deleted` | wake on deletion with a `DeletionEvent[T]` payload |
| `port.where(predicate)` | filter on artifact data |
| `port.debounce()` | collapse several same-generation matches into one run |
| `port.readonly()` | bind as input without making it a wake reason |
| `port.subclasses()` | match subclasses of the model too |
| `flow.any_of(a, b, ...)` | fan-in on any alternative |
| `flow.join(a, b, ..., key=...)` | correlated all-of wake for one key |
| `node.case(Model)` | expose one variant of a union result as a port |

```python
# not-run: illustrative
from reactifact import Artifact, Flow


class Question:
    pass


class Evidence:
    pass


class Approved:
    pass


flow = Flow("qa")
question = flow.input(Question)
scout = flow.node(scout_fn, inputs={"question": question}, name="scout")
answer = flow.node(
    answer_fn,
    inputs={
        "evidence": scout.updated.where(lambda e: e.score > 0.5),
        "question": question.readonly(),
    },
    name="answer",
)
flow.output(answer)
```

`flow.join` returns one port per input; bind all of them:

```python
# not-run: illustrative
report, question = flow.join(
    report_port,
    question_port,
    key=lambda item: item.thread_id,
)
```

The joined node wakes when one artifact of every joined type exists for the
key. Conditions on each port are respected.

## Node parameter resolution

| Annotation | What the body receives |
| --- | --- |
| `Question` | latest matching artifact payload (required) |
| `Question \| None` | latest payload or `None` |
| `Artifact[Question]` | artifact handle (id/version/data) |
| `list[Question]` | all matching payloads |
| `list[Artifact[Question]]` | all matching handles |
| `Context` | active context for direct queries/announcements |
| `LLMProvider` / registered resource type | injected service from `RuntimeResources` |

`flow.node(fn, inputs={"param": port})` binds the parameter by name; the
parameter annotation must be compatible with the port's payload type. A port
marked `.readonly()` still resolves the parameter, but does not wake the node.

## Lifecycle and deletes

Returns of `Deleted(...)` emit a `Deletion` marker and a delete event. Bind
`port.deleted` to a parameter typed `DeletionEvent[T]`:

```python
# not-run: illustrative
from reactifact import DeletionEvent, Flow


class Report:
    pass


class SeenDeleted:
    pass


def cleanup(event: DeletionEvent[Report]) -> SeenDeleted:
    return SeenDeleted(artifact_id=event.artifact_id)


flow = Flow("cleanup")
report = flow.input(Report)
seen = flow.node(
    cleanup,
    inputs={"event": report.deleted},
    name="seen_deleted",
)
flow.output(seen)
```

## Scope and history

`flow.node(..., scope="query_id")` restricts typed inputs to artifacts sharing
the trigger's correlation value. `Context` queries (`context.list_artifacts(T)`)
give explicit history access when a body needs all turns.

## Typed branches

When a node returns a union (`Billing | Support`), `node.case(Billing)` and
`node.case(Support)` are separate typed ports:

```python
# not-run: illustrative
billing = flow.node(bill_fn, inputs={"case": route.case(Billing)}, name="billing")
support = flow.node(support_fn, inputs={"case": route.case(Support)}, name="support")
```

Only the variant that was actually produced fires its case port.
