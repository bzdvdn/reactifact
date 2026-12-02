# Upgrading an existing app to reactifact 0.31

0.31 is additive: no public symbol is removed, and a 0.30 app keeps running.
This checklist is the short path for an agent updating code or reviewing a diff.
The full guide is `docs/en/migration-0.31.md`.

This is a historical checklist. For a current app use `migration-0.33.md`.
The `Read` API below was renamed to `Select` in 0.33, and `Binding` became
`Agent`.

## Keep the 0.30 structure

`Step.reads`/`produces`, `Agent` as pure work, `Binding.consumes`,
`Pipeline` as the definition, `Application` as the runnable app, and
`RunConfig` for resources all stay the same in 0.31. (0.33 later merges the
wake contract into `Agent` and renames `Read` to `Select`.) Do not reintroduce
`Step.consumes`, `StepGroup`, or direct agent calls.

## Input selection: `Select` (called `Read` in 0.31)

```python
from reactifact import Condition, Select

read = Select.by_field(Doc, "kind", "policy")       # one equality
read = Select.by_status(Doc, "ready")               # one equality on status
read = Select.where(                                # compound check
    Doc,
    Condition.all_of(
        Condition.not_equals("status", "draft"),
        Condition.equals("kind", "policy"),
    ),
)
```

- `select.describe()` returns a `SelectSpec` with `kind`, `events`, `read_only`,
  `condition` and `condition_data`.
- `StepContract.reads` now appears in contract JSON; condition strings are
  readable (`status == 'ready'`) instead of `<lambda>`.
- `where(fn)` and plain `Consume(..., condition=...)` keep working. Use a
  `Condition` when the check is compound; a single field is shorter with
  `by_field`/`by_status`.
- A condition selects inputs; a `Guard` decides whether the step runs at all.
  Do not replace `Guard.idempotent` with a condition.

## Prefer enum branch cases when the domain has one

```python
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

Labels in contracts/Mermaid use `.value`; `key` may return the member or its
`.value`; `default="billing"` resolves to `Kind.BILLING`. Do not mix strings
and enum members in one `cases` mapping.

## Optional upgrades

- `ToolUse(..., answer_id=AnswerKey)` or `answer_id_of=...` for a stable
  `ToolAnswer` id; use `on_event=` for `round_start` / `tool_call` /
  `tool_result` / `final`. Passing both id parameters is an error.
- `TurnContext.query_id` / `previous_history`, and
  `TurnContextStep(include_current=False)` when the current message should be
  excluded from history.
- `Scope("query_id", aliases=("turn_id",))` while old artifacts still carry the
  old field; the fallback warns.
- `CleanupPlan(terminal, scoped=..., keyed=..., scope=...)` when one turn has
  both arbitrary-id and `ArtifactKey` scratch artifacts.
- `await chat.session(id)` for a read-only `SessionView` in tests. Enter
  `async with app` for app-owned lifespan; `async with chat` still works but is
  not the canonical form.

## Check before finishing

- [ ] Contracts/UI snapshots include `reads` and readable conditions.
- [ ] No code compares `read.condition` to a lambda identity.
- [ ] Enum `cases` are not mixed with string keys.
- [ ] `ToolUse` does not pass both `answer_id` and `answer_id_of`.
- [ ] `pytest`, `mypy`, `ruff check`, and contract/UI tests pass.
