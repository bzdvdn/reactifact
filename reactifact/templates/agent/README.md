# Minimal reactifact agent

One typed `@step`, one `Pipeline`, no web layer and no API key. It is the
smallest project that still exercises the real runtime: a `Question` seed, an
`Answer` artifact, provenance and a trace.

```bash
uv sync
uv run reactifact run main:pipeline "hello"
uv run reactifact trace
```

`reactifact run` writes `.reactifact/traces.db`. `reactifact trace` renders the
latest run; add `--why` to see skipped work or `--wiring main:pipeline` to
overlay the run on the declared wiring.

## Canonical wiring

`pipeline.on(trigger, step)` declares the wake contract for one step:

```python
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")

app = pipeline.to_application()   # runnable Application
```

Use `Group(steps=[...], on=...)` and `pipeline.mount(group)` when several steps
share one policy or wake contract. `pipeline.on` is the shorter form for a
single step; both produce the same scheduling group.

## Inspect and gate

```bash
uv run reactifact validate main:pipeline --strict
uv run reactifact contracts main:pipeline --format table
uv run reactifact contracts main:pipeline --snapshot wiring.json
```

`pipeline.wiring()` is the same view in Python (`why`, `artifact`, `filter`,
`diff`, `overlay`). The contracts page is opt-in; this template does not add a
web layer.

## Make it yours

1. Replace `Question`/`Answer` in `main.py` with your domain models.
2. Replace the body of `answer`; typed parameters are inputs, the return
   annotation is the create contract.
3. Keep `pipeline` module-level so the CLI (`run`, `validate`, `contracts`) can
   load the same definition.

## Boundaries

This is a single-process script. For a scheduled loop use `reactifact new
daemon`; for authenticated SSE chat use `reactifact new app`. There is no
storage, auth or queue here on purpose.
