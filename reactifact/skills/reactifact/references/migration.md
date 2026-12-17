# Upgrading a reactifact app

## Current: 0.39 → 0.40

0.40 is the API consolidation release: one canonical name per concept. The
full guide with examples is `docs/en/migration-0.40.md`.

| Removed in 0.40 | Use instead |
| --- | --- |
| `Agent`, `ToolUseAgent`, `HITLToolAgent` | `Group`, `ToolUseGroup`, `HITLToolGroup` |
| `reactifact.agent` package | `reactifact._group` |
| `normalize_agents(...)` | `normalize_groups(...)` |
| `pipeline_agents(...)` fragment hook | `pipeline_groups(...)` |
| `FromKey(KEY)` | `Annotated[T, KEY]` (the `ResourceKey` itself) |
| `Pipeline.add(...)` | `pipeline.mount(...)` as a separate statement |
| `Runtime(agents=...)` / `validate_contracts(agents=...)` | `groups=...` |
| `Runtime(schedule=...)` | `turn_schedule=...` |
| `Pipeline.agents` / `Runtime.agents` / `Application.agents` | `.groups` |
| `Pipeline.schedule()` / `Runtime.schedule` | `.turn_schedule` |
| `Stage(... agents=...)` / `stage.agents` | `Stage(... groups=...)` / `stage.groups` |
| `Daemon.runner` | `Daemon.app` |
| `Step.read_specs()` | `Step.wake_specs()` |
| `Artifact.history` / `Artifact.at` / `Artifact.diff` | `context.version_history(...)` / `context.artifact_version(...)` |

Wiring before and after:

```python
from reactifact._group import Group
from reactifact._pipeline import Pipeline

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount([Group("answer", steps=[Answerer()], on=[Question])])
```

`Group` is the only scheduling unit; `.groups` is the only group list.
`Injected[T]` / `Inject()` and the FastAPI-style `Depends()` alias are
unchanged.

## Older upgrades

Older migration guides live in the repository under `docs/en/` (`migrating.md`
lists the current path and historical versions). An installed skill bundle
ships only this current checklist; for an older app, open the matching
`docs/en/migration-*.md` page in the reactifact repo.
