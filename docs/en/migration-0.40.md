> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.40.0

0.40 is the API consolidation release: one canonical name per concept and no
compatibility aliases. Everything else works as in 0.39; this guide is the full
checklist for removed names.

## 1. `Agent` → `Group`

`Group` is the authoring and scheduling unit. The compatibility names are gone:

| Removed | Replacement |
| --- | --- |
| `from reactifact import Agent` | `from reactifact import Group` (or `from reactifact._group import Group`) |
| `ToolUseAgent` | `ToolUseGroup` |
| `HITLToolAgent` | `HITLToolGroup` |
| `reactifact.agent` package | `reactifact._group` |
| `normalize_agents(...)` | `normalize_groups(...)` |
| `group.agents()` | `group.as_units()` |
| `pipeline.agents` / `application.agents` / `runtime.agents` | `.groups` |
| `pipeline_agents(...)` fragment hook | `pipeline_groups(...)` |
| `Stage(... agents=...)` / `stage.agents` | `Stage(... groups=...)` / `stage.groups` |

```python
# before (0.39)
from reactifact import Agent
flow = Agent("echo", steps=[Echo()], on=[Consume(Question)])
pipeline.on(Question, ToolUseAgent(system="...", tools=[]))

# after (0.40)
from reactifact._group import Group
flow = Group("echo", steps=[Echo()], on=[Consume(Question)])
pipeline.on(Question, ToolUseGroup(system="...", tools=[]))
```

## 2. Wiring: `Pipeline.add` is gone

`Pipeline.on(...)` creates a wired unit; `Pipeline.mount(...)` mounts already
built groups and returns the mounted groups. It no longer doubles as a fluent
`add(...)`:

```python
# before
pipeline = Pipeline(seed_type=Question, answer_type=Answer).add([answer])
```

```python
# after
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount([answer])
```

If you used `pipeline.add(group)` for chaining, assign the pipeline first and
call `pipeline.mount(...)` as a separate statement.

## 3. Runtime and validation keywords

`groups=` is the only spelling. `agents=` was removed from `Runtime`,
`validate_contracts` and `normalize_groups`:

```python
# before
Runtime(context, agents=[group])
validate_contracts(agents=[group], seeds=[Question], terminal=[Answer])

# after
Runtime(context, groups=[group])
validate_contracts(groups=[group], seeds=[Question], terminal=[Answer])
```

`Runtime(schedule=...)` is also gone; pass `turn_schedule=...`.
`Runtime.schedule` / `Application.schedule` / `Pipeline.schedule()` are gone;
read `turn_schedule` instead. `Pipeline.agents` and `Application.agents` are
gone; read `.groups`.

## 4. Keyed DI: `FromKey` is gone

Use the `ResourceKey` directly as the `Annotated` metadata:

```python
# before
from reactifact import FromKey
Primary = Annotated[str, FromKey(PRIMARY)]

# after
Primary = Annotated[str, PRIMARY]
```

Missing required keys still raise `LookupError`; `T | None` still returns
`None`. `Injected[T]` / `Inject()` / the FastAPI-style `Depends()` alias are
unchanged.

## 5. Deprecated bridges removed

| Removed | Replacement |
| --- | --- |
| `Daemon.runner` | `Daemon.app` |
| `Step.read_specs()` | `Step.wake_specs()` |
| `Artifact.history` | `context.version_history(artifact.id)` |
| `Artifact.at(version)` | `context.artifact_version(artifact.id, version)` |
| `Artifact.diff(...)` / `Artifact.get_all_versions()` | compare `context.artifact_version(...)` records yourself |
| `Pipeline.add(...)` | `pipeline.mount(...)` |
| fragment fallback `pipeline_agents(...)` | `pipeline_groups(...)` |
| `normalize_groups(..., agents=...)` | `groups=` and `.as_units()` |

`Artifact` is now purely a frozen handle; all version queries go through the
owning `Context`.

## 6. What stays

- Public `Consume` / `IdempotentConsume` are still the advanced runtime specs;
  imports from `reactifact.consume` are unchanged.
- `Depends()` remains a documented FastAPI-style alias for `Inject()`;
  `Injected[T]` is the preferred shorthand.
- `run_subflow(..., agents=...)`, `swarm(..., agents=...)` and the MCP/A2A router
  arguments keep their names: those parameters take a mapping or sequence of
  units, not a `Pipeline` alias.
- `docs/en/migration-0.40.md` is the current guide; older guides stay in the
  repository as history.
