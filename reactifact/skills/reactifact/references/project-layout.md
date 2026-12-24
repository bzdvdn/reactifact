# Project layout

A small reactifact app keeps the graph definition in one importable place and
exposes it as a `Flow` or a zero-argument factory for the CLI.

```
support/
  __init__.py
  models.py          # typed artifacts: Question, Answer, Ticket, ...
  nodes.py           # pure/async node callables (typed artifacts in/out)
  flow.py            # build_flow() -> Flow; FLOW = build_flow()
  resources.py       # typed clients, providers, sources, memory
  agents/            # optional split: router.py, answer.py, reports.py
    __init__.py
evals/
  qa.json            # dataset for dataset evaluation
tests/
  test_flow.py       # ScenarioLab assertions on artifacts/provenance
```

## `flow.py`

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text)


def build_flow() -> Flow:
    flow = Flow("support")
    question = flow.input(Question)
    out = flow.node(answer, inputs={"question": question}, name="answer")
    flow.output(out)
    return flow


FLOW = build_flow()
```

Keep node bodies in `nodes.py` (or feature modules) so `flow.py` reads as
wiring. `build_flow()` returns a fresh `Flow` per call; `FLOW` is the ready
definition for `flow.run(...)`, CLI `validate`/`contracts`/`run`, and tests.

## Resources and configuration

Keep provider/client construction in `resources.py` or an app factory. Inject
typed resources into node callables or read `context.resources` inside a node
that needs several services. Never put secrets in `models.py` or commit them in
`.env`; use environment/config loading at the app boundary.

## App entry point

```python
# not-run: illustrative
from reactifact import RunConfig
from support.flow import FLOW
from support.resources import build_resources

app = FLOW.compile(
    config=RunConfig(resources=build_resources(), traces=True),
)
```

For a long-running service add a transport module (`web.py`, `chat.py` or
`cli.py`) that builds the app once in its lifespan and mounts
`app.router()`/`app.chat(...)` as needed.

## CLI checks

```bash
reactifact validate support.flow:build_flow --strict
reactifact contracts support.flow:build_flow --format table
reactifact graph support.flow:build_flow
reactifact check support.flow:build_flow --evals evals/qa.json --overall 0.8
reactifact dev support.flow:build_flow
```

The CLI accepts a `Flow`, a zero-argument factory (`module:build_flow`), or an
`Application`/compiled Flow.

## Testing

Use `ScenarioLab(FLOW.compile(validate=False))` with `FakeLLM`/`ReplayLLM` and
seeded artifacts; assert on artifacts, paths and provenance relations. Keep
golden snapshots in `tests/golden/` only for runs whose shape is intentionally
frozen.
