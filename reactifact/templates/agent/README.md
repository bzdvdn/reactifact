# Minimal reactifact agent

One typed Flow node, no web layer and no API key. It is the
smallest project that still exercises the real runtime: a `Question` seed, an
`Answer` artifact, provenance and a trace.

```bash
uv sync
uv run reactifact run main:flow "hello"
uv run reactifact trace
```

`reactifact run` writes `.reactifact/traces.db`. `reactifact trace` renders the
latest run; add `--why` to see skipped work or `--wiring main:flow` to
overlay the run on the declared wiring.

## Canonical wiring

`flow.node` registers a typed callable bound to typed input ports:

```python
flow = Flow(name="agent")
question = flow.input(Question)
answer_node = flow.node(answer, inputs={"question": question}, name="answer")
flow.output(answer_node)

app = flow.compile()  # runnable Application
```

Each node reads from explicit input ports; no global type-based wake rules.

## Inspect and gate

```bash
uv run reactifact validate main:flow --strict
uv run reactifact contracts main:flow --format table
uv run reactifact contracts main:flow --snapshot wiring.json
```

`flow.wiring()` is the same view in Python (`why`, `artifact`, `filter`,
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
