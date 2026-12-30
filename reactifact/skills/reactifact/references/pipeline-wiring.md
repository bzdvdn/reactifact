# Flow contract and wiring

`Flow` is the declarative graph: typed inputs, nodes, ports, joins and
terminals. `Application` (from `flow.compile(...)`) owns execution.

## Static contract

```python
# not-run: illustrative — Question/Answer/Evidence are your models
from reactifact import Flow

flow = Flow(name="qa", allow_cycles=False)
question = flow.input(Question)
evidence = flow.node(scout, inputs={"question": question}, name="scout")
answer = flow.node(
    answer_fn,
    inputs={"question": question.readonly(), "evidence": evidence},
    name="answer",
)
flow.output(answer)
```

- `flow.input(Model)` declares typed external inputs; multiple inputs add
  additional seed types.
- `flow.node(fn, inputs={...}, name=...)` binds typed parameters by name and
  infers the node's output types from its return annotation.
- `flow.node(...).case(Model)` exposes one variant of a union return;
  `flow.any_of(...)` wakes on alternatives; `flow.join(..., key=...)` is a
  correlated all-of wake.
- `flow.output(port)` declares terminals. `flow.validate()` and
  `flow.compile()` use inputs/outputs and the nodes' return annotations to
  derive the seed/answer contract.
- `flow.watch(Model)` declares an extra observe-only type; pass
  `allow_cycles=True` or a list of expected cycle types to suppress warnings.

`flow.chain(source, f1, f2, ...)` is linear wiring sugar for a plain
A -> B -> C sequence: it mounts callable steps (or uses pre-mounted
`NodeHandle`s), binds each step's single compatible unbound input parameter to
the previous output, and returns the last node. Use a pre-mounted
`flow.node(fn, inputs={...})` handle as a step when it needs extra inputs or
options; ambiguous/missing compatible parameters raise `TypeError`. Links still
wake on the normal `created` port, so scheduling remains reactive.

`flow.fanout(source, f1, f2, ...)` is the parallel counterpart: it mounts
several independent consumers of one source (callables or pre-mounted
`NodeHandle`s), auto-binds each branch, and returns handles in order; feed them
to `flow.join(...)`/`flow.any_of(...)` or connect downstream. `stage.fanout(...)`
works inside a stage; ambiguous/missing matches raise `TypeError` with rollback.

`flow.validate()` returns a report; `flow.compile()` validates by default.
`validate=False` is for a deliberately partial/dynamic graph; `strict=True`
also rejects warnings.

## Ports and node readings

- A port is the wake contract; its lifecycle methods select events:
  `.created` (default), `.updated`, `.changed`, `.deleted`, plus `.where`,
  `.debounce`, `.readonly` and `.subclasses`.
- A node parameter is a typed read: `T`, `Artifact[T]`, `T | None`,
  `list[T]`, `list[Artifact[T]]`, or `Context` for low-level queries.
- `flow.node(..., inputs={"param": port})` binds the node's parameter to the
  port. The anomaly of a port with no explicit lifecycle is created-only.
- To wake on a value condition, put `.where(lambda data: ...)` on the port; to
  run once for a batch of matches, add `.debounce()`.

## Conditional routing

Return a union from one node and select each variant with `node.case(Model)`:

```python
# not-run: illustrative
class Billing(BaseModel):
    order_id: str

class Support(BaseModel):
    topic: str

def route(request: Request) -> Billing | Support:
    return Billing(order_id="inv-1") if "invoice" in request.text else Support(topic="general")

flow = Flow("router")
request = flow.input(Request)
routed = flow.node(route, inputs={"request": request}, name="route")
billing = flow.node(
    billing_fn,
    inputs={"billing": routed.case(Billing)},
    name="billing",
)
support = flow.node(
    support_fn,
    inputs={"support": routed.case(Support)},
    name="support",
)
flow.output(billing).output(support)
```

For routing by a string/field with a deterministic fallback use
`add_router(flow, Router(), source=...)` from `reactifact.recipes`. For a
join barrier across correlated types use `flow.join(a, b, key=...)`.

Use an enum or a shared `Literal` when the case set is a domain vocabulary; the
producer and the `case` calls then agree on the same model classes.

## Ordered phases

Flow scheduling is event-driven; explicit ordering comes from artifact
dependencies: bind phase B's input port to phase A's output. For strict phase
barriers around prebuilt runtime groups, `RunConfig`/`Pipeline` stage helpers
remain available to legacy integrations. In a Flow, prefer adding a small
barrier artifact and making the next node consume it.

## Validate and inspect

```python
report = flow.validate()
if not report.ok:
    raise RuntimeError(report.render())

# Registered pydantic services are not artifact inputs:
report = flow.validate(resource_types=[Settings])

print(flow.wiring().to_text())
print(flow.describe().to_dict())
print(flow.mermaid())
print(flow.artifacts())
```

Typical contract errors:

| Code | Meaning |
| --- | --- |
| `unknown_input` | a consumed type has no producer and is not an input |
| `dead_output` | a produced type is neither consumed nor terminal |
| `never_scheduled` | a node can never wake from the declared ports |
| `unreachable` | a node is not reachable from the declared inputs |
| `cycle` | a loop is not bounded by a budget or `allow_cycles` |
| `uncleaned_scratch` | a scratch artifact has no cleanup builder |

CLI equivalents: `reactifact validate <module|module:factory> --strict`,
`reactifact graph <module|module:factory>`, `reactifact contracts
<module|module:factory> --format table`. A CLI source may be a ready `Flow`,
an `Application`/compiled Flow, a list of runtime units, or a zero-argument
factory.

For topology drift in CI:

```bash
reactifact contracts app.flow:build_flow --snapshot wiring.json
reactifact contracts app.flow:build_flow --diff wiring.json --fail-on-drift
```

`flow.wiring()` is the in-code reading view: wake, gate, reads, produces,
deletes, scope. `flow.describe()` returns the `ContractReport` plus seed/answer
schemas; `flow.mermaid()` renders the declared topology.

## When to use what

| Need | Use |
| --- | --- |
| one typed transformation | `flow.node(fn, inputs={...})` |
| linear A -> B -> C chain | `flow.chain(source, f1, f2, ...)` / `stage.chain(...)` |
| parallel branches from one source | `flow.fanout(source, f1, f2, ...)` / `stage.fanout(...)` |
| multiple outputs from a node | return a tuple/list of models or `Artifact`s |
| route a union result | `node.case(Model)` |
| one of several runtime type variants | `flow.any_of(...)` |
| wait for several correlated artifacts | `flow.join(...)` |
| observe without waking | `port.readonly()` |
| filter or collapse events | `port.where(...)`, `port.debounce()` |
| a known reusable pattern | a `reactifact.recipes` builder |
| a loop | artifact cycle bounded by `Budget`; declare `allow_cycles` if expected |

Do not call another node directly. Connect ports; the runtime derives order from
the artifacts that exist.
