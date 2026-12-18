> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.31.0

0.31 is an additive authoring release: apps written against 0.30 keep working
without a rewrite. It adds structured `Read` introspection, declarative
conditions, enum branch cases and a few lifecycle/cleanup helpers. No public
symbol is removed or renamed.

## `Read` introspection and conditions

`Read.by_field`/`by_status` now return a declarative `Condition` instead of an
opaque lambda. Runtime filtering is unchanged; the difference is that the
condition is readable in contracts and diagnostics:

```python
from reactifact.selector import Condition, Read

active = Condition.all_of(
    Condition.not_equals("status", "draft"),
    Condition.equals("kind", "policy"),
)

read = Read.where(Doc, active)
read.describe().condition   # "(status != 'draft') and (kind == 'policy')"
```

`Read.describe()` returns a `ReadSpec` (`artifact`, `kind`, `events`,
`read_only`, `condition`, `condition_data`). `StepContract.reads` in the JSON
contract report exposes the same read set; condition text is now
`status == 'ready'` instead of `<lambda>`.

Plain callables and `Read.where(...)` keep working. Use a `Condition` only when
you need a compound check; a single equality still reads best as
`Read.by_field(Doc, "kind", "policy")` or `Annotated[Doc, When(...)]`.

## Enum branch cases

`Pipeline.branch` accepts members of one `Enum` for `cases`/`default`; labels
in contracts, JSON, HTML and Mermaid use `.value`:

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

`key` may return the member or its `.value`. `default="billing"` resolves to
`Kind.BILLING`. Do not mix strings and enum members in one `cases` mapping;
`Pipeline.branch` rejects that explicitly.

## Stable `ToolAnswer` ids and loop events

`ToolUse`/`ToolUseHITL` accept `answer_id=` (an `ArtifactKey[ToolAnswer]` or a
literal string) or `answer_id_of(trigger, query_id)`. Passing both raises
`TypeError`. The write uses `create_once`, so a repeated run for the same turn
does not create a duplicate; it does not skip the loop by itself.

`on_event(name, payload)` on `ToolUse`/`NativeToolUse` reports `round_start`,
`tool_call`, `tool_result` and `final` in both loops. Native progress continues
to use `Context.announce`; the `@tool(progress=...)` status is emitted once.

## `TurnContext` additions

`TurnContext` gains `query_id` and `previous_history`;
`TurnContextStep(include_current=False)` excludes the current message from
`history`; `TurnContextStep[Payload]` is generic for a domain payload.
`TurnFacts` gains the same fields with defaults at the end of the dataclass, so
keyword and existing positional construction keep working.

## `Scope` aliases

`Scope("query_id", aliases=("turn_id",))` accepts a renamed correlation field.
The primary field wins; falling back to an alias emits a `UserWarning` so the
remaining legacy artifacts stay visible.

## Cleanup and session inspection

- `CleanupStep` is the typed delete-only base; `CleanupPlan(terminal, scoped=...,
  keyed=..., scope=...)` combines scoped and `ArtifactKey` cleanup in one step.
  Both are exported from `reactifact.recipes`.
- `await chat.session(id)` returns a read-only `SessionView` with `.context`
  and `.checkpoints()` for tests and diagnostics. It does not invoke a per-turn
  resource factory.

## Application lifecycle

A `Chat` created by `app.chat()` inherits the `Application` lifecycle. Enter
`async with app` (or the FastAPI lifespan), not `async with chat`; `async with
chat` still works by entering the owning app for you. `app.chat(config=...)`
replaces the app config as a whole and keeps the config's own lifespan.

## Upgrade checklist

- [ ] Upgrade the dependency; no public API was removed.
- [ ] If contracts JSON is snapshotted, account for the new `reads` key and
      readable condition strings.
- [ ] If you inspected `read.condition is my_lambda`, use `read.describe()` or
      `Condition.predicate(...)`; runtime behavior is unchanged.
- [ ] For enum branches, remove mixed string/enum `cases` keys and rely on
      `.value` labels.
- [ ] For app-owned lifespan, keep `async with app` (or FastAPI lifespan) around
      chat calls.
- [ ] Run `pytest`, `mypy`, `ruff check` and your contract/UI snapshot tests.
