# Upgrading an existing app to reactifact 0.32

0.32 removes no public symbol. The full guide is `docs/en/migration-0.32.md`.

This is a historical checklist. For the current authoring model see
`migration-0.33.md` (`Agent` owns `consumes`; `Select` replaces `Read`).

## Breaking: memory callbacks

`WindowSummarizer`, `RollingDigestSummarizer`, `llm_summarizer`,
`llm_digest_summarizer` and `ChatMemory.summarize` now pass `RuntimeResources`,
not `Context`:

```python
# before
async def summarize(context, previous, stale): ...
# after
async def summarize(resources, previous, stale): ...
```

Use `resources.llm` or another registered value. `RuntimeResources` itself is
injectable into a step, so a custom summarizer no longer needs `Context`.

## Required services fail loudly

Keep `llm: LLMProvider` when the provider is guaranteed; a missing one now
raises `MissingResourceError` instead of receiving the trigger artifact. Use
`LLMProvider | None` only for a real offline/fallback branch.

## Keyed DI

For two instances of one type, a `list`, a `Callable` or a scalar, use the
existing `ResourceKey` plus `FromKey`:

```python
Primary = Annotated[TokenBudget, FromKey(PRIMARY_BUDGET)]
Providers = Annotated[list[DocProvider], FromKey(DOCUMENT_PROVIDERS)]
```

`RuntimeResources` is injectable when several keys are needed in one body.
`FromKey` inputs never enter `reads`, contracts or tool schemas. Do not build
wrapper classes just to make a value injectable.

## Staged turns and TurnContext

- `RunConfig(drain_unmatched_events=False)` keeps events that no binding can
  consume after a completed staged turn (the default drops them).
- `RunConfig(post_turn=...)` is the cleanup hook after the schedule and before
  the final save.
- `TurnContextStep(id_prefix=..., id_of=..., scratch=True)` and
  `turn.cleanup(terminal, scope=...)` customize the id and clean up the
  per-turn artifact.

## Validation and native calls

- `Pipeline.validate(resource_types=[Settings])` and
  `Application(..., resource_types=[...])` understand registered pydantic
  services; a `RuntimeResources` instance auto-contributes its types.
- `pipeline.validate()` warns on `staged_dead_edge` and `uncleaned_scratch`.
- `native_complete` accepts a `Context`, `RuntimeResources`, `LLMProvider` or
  `None`.

## Check before finishing

- [ ] Custom memory callbacks take `RuntimeResources`.
- [ ] Required provider annotations are guaranteed; optional paths use `| None`.
- [ ] Keyed values use `FromKey`, not wrapper classes.
- [ ] Staged turns do not depend on silently persisting unmatched events.
- [ ] `pytest`, `mypy`, `ruff check`, contract/UI tests pass.
