# API stability

reactifact is pre-1.0 (`0.x`) and ships additive releases frequently. This page
is the contract for what may change between minor versions, so an application
can pin a version and know which parts it is betting on.

The 1.0 freeze plan in the [roadmap](../roadmap.md) defines three tiers. They
apply today as the review policy for every PR — the freeze starts before 1.0,
not at it.

## Tiers

### Core — frozen hardest

The typed graph runtime and its state model:

- `Context`, `Artifact`, `ArtifactKey`, `View`
- `Flow`, `FlowStage`, `NodeHandle`, `Port` (`InputPort`, `AnyOfPort`),
  lifecycle ports, `Stage`/`StagedSchedule`
- `Effects`, `Handle`, `Patch` operations (`Create`, `Update`, `Delete`,
  `Link`, `Unlink`, `Relation`), `Linked`
- `Application`, `RunConfig`, `RuntimeResources`, `Budget`, `RunResult`,
  `RunOutcome`, `RunStats`
- `Source`, `Tool`, `FunctionTool`, `ToolOutput`, `Injected`, `Unscoped`,
  `Depends`
- provenance relations and `AuditReport`/`build_report`/`context_hash`
- HITL/outbox: `Human`, `PendingQuestion`, `PendingAction` (including outcome
  states `pending`/`dispatched`/`failed`/`unknown` and `receipt`), `Outbox`,
  `DispatchOutcome`, `DispatchFailedError`, `DispatchUnknownError`
- `register_type`, `validate_contracts`, validation reports

Changes here are limited to:

- **additive** options with defaults (a new optional keyword, a new port
  method, a new artifact type);
- a **deprecation** (documented in `CHANGELOG.md`, kept for at least one minor
  release with a migration note);
- a **breaking change** only with a migration guide (`docs/en/migration-<ver>.md`)
  and an explicit `CHANGELOG.md` entry.

### In the box — stable, evolves faster

`ScenarioLab` and the pytest plugin, `Tracer`/`TraceStore`/dashboard/exporters,
providers, recipes, eval/datasets/judges, knowledge ingestion/retrieval,
masking, guardrails, authz/quota, MCP, A2A, web/chat adapters, `ToolLoop` and
`ToolPolicy`.

Additive changes are normal here. Removals and signature changes still follow
the same deprecation rule as Core.

### Recipes — fastest-growing layer

`reactifact.recipes` builders and their options. New recipes and options are
additive; existing recipe constructors keep their keyword names. Recipes may
gain new optional arguments in a minor release without a deprecation window,
but removing or renaming an existing argument follows the Core deprecation
rule.

## How the policy is enforced

`tests/test_public_api.py` pins two things in
`tests/fixtures/public_api.json`:

1. **Every module-level `__all__`** in the package (excluding `legacy` and
   `templates`) — module additions, symbol additions and symbol removals all
   fail until the snapshot is refreshed intentionally.
2. **The parameter shape of every class/function exported from `reactifact`**
   (name, kind, required) — a removed parameter, a changed kind or a new
   required parameter is a breaking change.

The same module asserts the Core-tier lists in code. A PR that changes the
public surface must include the updated snapshot in its diff:

```bash
.venv/bin/python tests/test_public_api.py --update
# or
UPDATE_PUBLIC_API=1 .venv/bin/python -m pytest tests/test_public_api.py
```

`tests/test_version.py` additionally checks that the version in `pyproject.toml`,
the installed distribution metadata, `reactifact.__version__` and the newest
`CHANGELOG.md` section agree, so a release cannot ship with a stale version
line.

## What this does not promise

- The snapshot records names and parameter shapes, not behaviour, defaults or
  type semantics. Behaviour is pinned by the contract suite named in
  [Scheduler semantics](scheduler-semantics.md) and by the documentation's
  claim-to-test mapping.
- Optional extras (`knowledge-pdf`, `pg`, `sandbox`, …) and their external SDKs
  are dependencies, not part of this surface.
- `reactifact.legacy` exists only as a frozen canonicalization reference and is
  excluded from the public API snapshot on purpose.

## Deprecation workflow

1. Add the new spelling alongside the old one; the old one keeps working.
2. Mark the old name in the docstring and add a `Deprecated` note in
   `CHANGELOG.md` naming the replacement and the earliest removal version.
3. Remove it in a later minor release, with a migration guide and a
   `CHANGELOG.md` entry under `### Removed`.
4. Refresh the API snapshot in the same PR as the removal.
