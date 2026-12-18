> **Historical guide.** This page documents an older reactifact version and is kept for upgrade reference. For current code use the typed `Flow` API — see [Quickstart](quickstart.md) and [Concepts](concepts.md).

# Migrating to reactifact 0.32.0

0.32 is a correctness and authoring-ergonomics release. No public symbol is
removed, but **memory callbacks change shape** and required service parameters
now fail loudly instead of falling through to an artifact.

## Memory callbacks receive `RuntimeResources`

`WindowSummarizer`, `RollingDigestSummarizer`, `llm_summarizer`,
`llm_digest_summarizer` and `ChatMemory.summarize` no longer pass a `Context` to
the callback. Use `resources.llm` or any other registered value:

```python
# before
async def summarize(context: Context, previous: str, stale: list[Artifact[Any]]):
    return await llm_reply(context.resources.llm, ...)

# after
async def summarize(resources: RuntimeResources, previous: str, stale: list[Artifact[Any]]):
    return await llm_reply(resources.llm, ...)
```

`WindowSummarizer` uses `(resources, history)`; the digest recipe uses
`(resources, previous_text, stale_artifacts)`. `RuntimeResources` is itself
injectable into a step, so a custom summarizer no longer needs `Context`.

## Typed keyed DI: `ResourceKey` + `FromKey`

Unique collaborators still inject by type. For values that are not unique by
type — two stores, a `list`, a `Callable`, a scalar — use the existing
`ResourceKey` and the new explicit marker:

```python
from typing import Annotated
from reactifact import FromKey, ResourceKey

PRIMARY = ResourceKey[Store]("primary")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")

Primary = Annotated[Store, FromKey(PRIMARY)]
Providers = Annotated[list[DocumentProvider], FromKey(PROVIDERS)]

async def run(self, primary: Primary, providers: Providers) -> ...:
    ...
```

`FromKey` parameters are resources, not artifacts: they are excluded from
`reads`, contracts and tool JSON schemas. A required key raises `LookupError`;
`T | None` returns `None`. `RuntimeResources` is injectable directly when a
step needs several keys in one body:

```python
async def run(self, resources: RuntimeResources) -> ...:
    primary = resources.require(PRIMARY)
```

## Required services fail loudly

A plain service annotation is required. If `llm: LLMProvider` (or a client,
protocol, dataclass collaborator) has no registered resource, the step raises
`MissingResourceError` before artifact lookup. It can never silently receive
the trigger artifact.

Use `LLMProvider | None` only when the step has a real offline/fallback path;
it returns `None` when the provider is absent.

## Staged turns: drain and post-turn

A completed staged turn now drops pending events that no binding can consume,
then saves the at-rest queue. `RunConfig(drain_unmatched_events=False)` keeps
them for debugging. `RunConfig(post_turn=...)` runs once after the schedule and
before the final save; use it instead of `reply`-hook cleanup:

```python
RunConfig(
    drain_unmatched_events=True,
    post_turn=lambda ctx: ...,
)
```

## `TurnContextStep` ids and cleanup

```python
turn = TurnContextStep(
    Question,
    id_prefix="ctx",                  # or id_of=lambda facts: ...
    scratch=True,                     # validation hint
)
cleanup = turn.cleanup(AnswerKey, scope="query_id")
pipeline.mount([turn, cleanup])
```

`id_of(facts)` wins over `id_prefix`; `cleanup(...)` returns a `CleanupPlan`.
`scratch=True` makes `Pipeline.validate()` warn when no `deletes`/cleanup covers
the per-turn artifact.

## Resource-aware validation and staged diagnostics

`Pipeline.validate(resource_types=[Settings])` and
`Application(pipeline, resource_types=[Settings])` treat registered pydantic
services as available inputs. An `Application` with a `RuntimeResources`
instance auto-picks its `registered_types`.

`Pipeline.validate()` now also reports:

- `staged_dead_edge` — a type is consumed only by an earlier stage without
  `reopen=True`;
- `uncleaned_scratch` — a `scratch=True` artifact has no cleanup/deletes.

## Provider-only `native_complete`

`native_complete` accepts a `Context`, a `RuntimeResources`, an `LLMProvider`,
or `None`; only the provider is used:

```python
await native_complete(resources, messages=..., tools=...)
```

`run_tool_loop` remains the multi-round wrapper.

## Upgrade checklist

- [ ] Update custom `WindowSummarizer`/`RollingDigestSummarizer`/`ChatMemory`
      callbacks to take `RuntimeResources` instead of `Context`.
- [ ] Keep `llm: LLMProvider` if the provider is guaranteed; use
      `LLMProvider | None` only for a fallback path.
- [ ] For duplicate types or `list`/`Callable`/scalar values, add
      `Annotated[T, FromKey(KEY)]`; do not add wrapper classes.
- [ ] If staged turns previously relied on leftover pending events, set
      `drain_unmatched_events=False` or consume them explicitly.
- [ ] Add `resource_types=` where validation reads registered pydantic services
      through a resources factory.
- [ ] Run `pytest`, `mypy`, `ruff check` and contract/UI snapshot tests.
