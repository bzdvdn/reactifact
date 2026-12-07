# Scheduled reactifact daemon

A scheduled agent loop, not a web server. Every tick seeds a `Tick`, runs one
reactive pipeline and writes a `Report`; the loop owns one `Application` and
closes it on shutdown. LLM/budget settings are configuration, and an empty LLM
profile keeps the template offline with an honest report.

```bash
uv sync
cp .env.example .env
uv run python -m app.main
```

One tick and exit (CI/smoke):

```bash
APP_RUN_ONCE=true uv run python -m app.main
```

## Canonical composition

`app/runner.py` exposes the settings-independent definition and one app builder:

```python
pipeline = build_pipeline()                       # module-level for the CLI

def build_app(settings):
    return build_pipeline(timeout=settings.agent_timeout_seconds).to_application(
        config=build_run_config(settings)
    )
```

`app/main.py` builds the app once and lets `Application.daemon` own the loop:

```python
app = build_app(settings)
async with app:
    await app.daemon(seed_source=next_tick, interval=settings.interval_seconds).serve()
```

`RunConfig.resources` is a factory, so every tick gets a fresh
`RuntimeResources` (LLM client, principal) and the runtime closes it after the
run; `async with app` closes the trace store. Do not rebuild the app inside a
tick.

## Inspect and gate

```bash
uv run reactifact validate app.runner:pipeline --strict
uv run reactifact contracts app.runner:pipeline --format table
uv run reactifact contracts app.runner:pipeline --snapshot wiring.json
uv run reactifact trace data/traces.db --wiring app.runner:pipeline
```

`pipeline.wiring()`/`why`/`overlay` are available in Python for the same
diagnostics.

## What is in the box

```text
app/
  main.py       # signal handling + Application.daemon
  runner.py     # pipeline, RunConfig, build_app, run_once
  monitor.py    # the monitor @step
  models.py     # Tick, Report
  prompts.py    # prompt text outside the step
  resources.py  # per-run RuntimeResources (LLM + service principal)
  config.py     # interval, LLM profile, budgets, tracing
  llm.py        # LLMSpec from the llm_* profile
```

## LLM profile

The template has one provider profile; there is no preset table to drift from
the library:

```dotenv
APP_LLM_BASE_URL=https://openrouter.ai/api/v1
APP_LLM_MODEL=<provider/model>
APP_LLM_API_KEY=<key>
```

`build_llm` maps the `llm_*` settings through
`LLMSpec.from_mapping(..., prefix="llm_")`; `APP_LLM_PROVIDER` is optional:
`openrouter` and `ollama` are inferred from the base URL, anything else is
treated as an OpenAI-compatible endpoint. `ollama` needs no key. Leave base URL
and model empty to stay offline. In production `validate_runtime()` fails fast
on a partial profile or a missing key.

## Production notes

- Graceful shutdown: `Application.daemon` installs `SIGINT`/`SIGTERM`
  handlers; the current tick finishes and the app closes.
- One process owns one tick at a time; scale by running separate daemons with a
  queue/lease, not by adding threads to this loop.
- `RunConfig.resources` is per-tick (loop-safe); shared DB/Qdrant clients belong
  in `RunConfig.lifespan` or process startup/shutdown.
- `APP_RUN_ONCE=true` is the smoke-test/one-shot mode; no infinite loop.
- Traces go to `APP_TRACE_PATH` when tracing is enabled.

Replace `monitor` with your real domain step; keep the loop, settings,
`build_app` and graceful shutdown.
