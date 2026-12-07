# Pipeline contract and wiring

`Pipeline` is the declarative part of an app. It owns the typed contract and
the wiring; `Application` owns execution.

## Static contract

```python
pipeline = Pipeline(
    name="qa",
    seed_type=Question,              # primary input (Chat/HTTP/tool)
    seed_field="text",               # field Chat uses for a user message
    answer_type=Answer,              # primary terminal
    extra_seed_types=[Evidence],     # additional valid inputs
    extra_terminal_types=[Refusal],  # additional valid finals
    allow_cycles=True,               # or a list of expected artifact types
)
```

- `seed_type` / `answer_type` are the public contract used by `Chat`, HTTP,
  `app.as_tool()` and `Pipeline.describe()`.
- `extra_seed_types` / `extra_terminal_types` are validation-only; they let the
  static check accept inputs/finals that are not the primary pair.
- `allow_cycles=True` (or a list of types) suppresses expected-cycle warnings;
  it does not create a loop.
- `seed_field` is only for the chat/HTTP message wrapper; it is not a model
  field rename.

Call `pipeline.validate()` for a report; `pipeline.to_application()` does it
by default and freezes the wiring.

## Wire groups

```python
pipeline.on(Question, answer, name="answer")
```

- `pipeline.on(...)` adds one step; `pipeline.on(trigger, Group(steps=[...]))`
  creates a reusable `Group` and adds it. Several steps need an explicit
  `Group`.
- `Group(steps=[...], on=[...], name=...)` creates the scheduling unit
  when you need to keep/reuse it.
- `StepReaction(step, on=...)` / `group.step(step, on=...)` gives one step its
  own wake contract inside the group; the group wakes on the union.
- `mount(group|fragment|sequence)` adds an already-built unit; use it when the group already declares `on=` or you are mounting a fragment/sequence. `pipeline.on` is point wiring, not a replacement for `mount`.
- A pipeline fragment (tool loop, recipe) exposes `pipeline_groups(...)`;
  `pipeline.on(trigger, fragment)` calls it (`pipeline_agents` remains a
  compatibility alias, deprecated for new code).
- Multiple agents may consume the same type; several producers of one type
  are normal.

Step annotations are inputs; `on=` is the wake contract for the group. A step
without a reaction also gates on its required typed inputs (event + readiness);
a `StepReaction` replaces that gate, making the typed parameters pure reads.
`Select` only chooses which artifact a parameter reads.

## Conditional routing

```python
billing = Group(steps=[billing_step], on=Route, name="billing")
technical = Group(steps=[technical_step], on=Route, name="technical")
general = Group(steps=[general_step], on=Route, name="general")

pipeline.branch(
    on=Route,
    key=lambda route: route.kind,
    cases={"billing": billing, "technical": technical},
    default="general",                 # case name, not an agent
    names={"billing": "billing_path"}, # optional agent names
)
```

Cases may also be members of one `Enum`; the label in contracts/Mermaid is the
enum's `.value`, and `key` may return either the member or its `.value`:

```python
# not-run: illustrative
from enum import StrEnum

class Kind(StrEnum):
    BILLING = "billing"
    TECHNICAL = "technical"

pipeline.branch(
    on=Route,
    key=lambda route: route.kind,
    cases={Kind.BILLING: billing, Kind.TECHNICAL: technical},
    default=Kind.BILLING,
)
```

Use an enum when the case set is a domain type shared by the producer and the
routing table; the producer and branch then agree on one vocabulary. Small
local flows can use plain strings. Do not mix strings and enum members in one
`cases` mapping; labels always come from `.value`, and `default="billing"`
still resolves to `Kind.BILLING`.

`branch` gates only the `Route` event. It does not prove that only one case can
produce a given artifact; exclusivity is a property of the case steps and their
guards. `pipeline.branches` exposes the declared groups for introspection.

## Ordered stages

```python
with pipeline.stage("collect"):
    pipeline.on(Question, collector, name="collect")

with pipeline.stage("answer"):
    pipeline.on(Evidence, answerer, name="answer")
```

- A stage is a quiescence barrier: its agents stay reactive, then the next
  stage starts.
- Once a pipeline has stages, all agents must be inside stages; a flat
  pipeline cannot be mixed with stages.
- `Pipeline.stage(..., reopen=True)` allows a later event to re-enter an
  earlier stage; `wake="context"` / `wake="events"` select the stage seed
  semantics.
- The turn schedule follows the definition: staged when stages exist,
  reactive otherwise.

## Validate and inspect

```python
report = pipeline.validate()
if not report.ok:
    raise RuntimeError(report.render())

# Registered pydantic services are not artifact inputs:
report = pipeline.validate(resource_types=[Settings])

pipeline.describe()       # contract + seed/answer JSON Schemas
pipeline.mermaid()        # declared topology
```

Typical contract errors:

| Code | Meaning |
| --- | --- |
| `unknown_input` | a consumed type has no producer and is not a seed |
| `dead_output` | a produced type is neither consumed nor terminal |
| `never_scheduled` | an agent can never wake from the declared contract |
| `unreachable` | an agent/step is not reachable from the seed set |
| `cycle` | a loop is not bounded by a budget or `allow_cycles` |
| `staged_dead_edge` | a type is consumed only by an earlier stage without `reopen=True` |
| `uncleaned_scratch` | a `scratch=True` artifact has no `deletes`/`CleanupPlan` |

CLI equivalents: `reactifact validate <module|module:factory> --strict`,
`reactifact graph <module|module:factory>`, `reactifact contracts
<module|module:factory> --format table`. A CLI source may also be a ready
`Pipeline`/`Application`; `contracts` keeps its schemas and validated wiring.

For topology drift in CI:

```bash
reactifact contracts app.pipeline:build_pipeline --snapshot wiring.json
reactifact contracts app.pipeline:build_pipeline --diff wiring.json --fail-on-drift
```

`pipeline.wiring()` is the in-code reading view: `wake`, `gate`, `reads`,
`produces`, `deletes`, `scope`; `gate=implicit` marks typed readiness,
`select`/`reaction`/`branch` name an explicit source. Use `why`, `artifact`,
`filter`, `diff`, `overlay(trace)` and `to_mermaid()` for targeted views.

## When to use what

| Need | Use |
| --- | --- |
| one group, one wake set | `pipeline.on(...)` |
| reusable wiring or a recipe fragment | `pipeline.mount(...)` |
| a step that outputs an artifact directly | `pipeline.on(..., step)` |
| one of several cases by a field | `pipeline.branch(on=..., key=..., cases=...)`; cases accept Groups, raw Steps or sequences |
| strict phases with barriers | `pipeline.stage(...)` |
| several producers of one type | multiple agents; no extra edges |
| a loop | artifact cycle bounded by `Budget`; declare `allow_cycles` if expected |

Do not call another agent/step directly. Declare a producer and a consumer; the
runtime derives the order from the artifacts that exist.
