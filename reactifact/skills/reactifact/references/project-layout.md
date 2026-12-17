# Project layout and scaffolding

Start from the generated template instead of inventing a layout:

```bash
reactifact new app my-app       # FastAPI + chat + tests
reactifact new daemon my-job    # interval worker + tests
```

The generated projects are the canonical shape. A small app is usually:

```text
app/
  __init__.py
  models.py          # pydantic artifact types
  agents/            # one capability per file (or steps.py for small apps)
    __init__.py
    answer.py
  pipeline.py        # PIPELINE definition + wiring
  resources.py       # RuntimeResources / per-user factory
  config.py          # Settings + build_run_config
  main.py            # app = build_app() / FastAPI wiring
  knowledge/         # optional: build_pipeline + REGISTRY (reactifact-knowledge)
tests/
  test_pipeline.py
```

Keep the boundaries:

- **models** are typed artifacts, not containers for services;
- **agents/steps** are pure work; they receive typed inputs/resources;
- **pipeline** is the static contract and wiring;
- **resources** is the only place for clients, LLM providers and per-user
  dependencies;
- **config** maps environment/settings into `RunConfig`;
- **main** builds the `Application` and transport.

If the app ingests a document corpus, `knowledge/` holds the connector,
embedder and index wiring plus the `REGISTRY` used by
`reactifact knowledge sync`; steps receive only `IndexSource`, never the
ingestion pipeline. See `reactifact-knowledge` (and `reactifact-rag` for the
query-time sources) and `docs/en/knowledge.md#putting-it-in-an-app`.

## Canonical modules

```python
# app/pipeline.py
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from app.agents.answer import answer
from app.models import Answer, Question

PIPELINE = Pipeline(seed_type=Question, answer_type=Answer)
PIPELINE.on(Question, answer, name="answer")
```

```python
# app/resources.py
from reactifact import RuntimeResources
from app.llm import build_llm

def build_resources(*, user: str = "default") -> RuntimeResources:
    resources = RuntimeResources(llm=build_llm())
    # resources.register(Catalog, Catalog(...))
    return resources
```

```python
# app/main.py
from reactifact import Application, RunConfig
from app.pipeline import PIPELINE
from app.resources import build_resources

def build_app() -> Application:
    return PIPELINE.to_application(
        config=RunConfig(
            resources=lambda ctx: build_resources(
                user=ctx.request.get("user", "default")
            ),
            traces=True,
        ),
    )

app = build_app()
```

For a one-shot CLI use `app.run(seed)`; for HTTP use `app.http()` or
`create_http_app`; for chat use `app.chat(store=...)`.

## CLI checks

```bash
reactifact run app.pipeline:PIPELINE "hello"
reactifact validate app.pipeline:PIPELINE
reactifact graph app.pipeline:PIPELINE
reactifact contracts app.pipeline:PIPELINE
reactifact check app.pipeline:PIPELINE
```

`reactifact dev app.main:create_app` serves the generated FastAPI app (or
just `reactifact dev` in the project root), `reactifact new app` creates
the FastAPI/chat template, and `reactifact new daemon` creates the scheduled
worker. Use `reactifact doctor` for environment/config diagnostics.

## Tests

- `app.test_client()` gives an isolated in-memory test app.
- `ScenarioLab` is for multi-turn/scenario assertions; see
  `reactifact-testing`.
- Keep a deterministic no-LLM path (`FakeLLM` or a calc-only step) so tests run
  without network keys.

Do not put `RuntimeResources()` construction in every step or module. Build it
once per app (or once per user/session in a factory) and let the runtime inject
it. See `injection.md` and `application.md`.
