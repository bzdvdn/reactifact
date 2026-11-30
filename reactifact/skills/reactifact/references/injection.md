# Injection — typed resources in steps and tools

reactifact has two different kinds of typed input:

- **artifacts** — data in the `Context` (`Question`, `Evidence`, `Answer`);
- **resources** — app collaborators in `RuntimeResources` (`Catalog`,
  `K8sClient`, a database, an authz policy).

A plain class parameter is a **resource**, not an artifact and not a model
argument. The runtime resolves it from `RuntimeResources` by type.

```python
# not-run: illustrative — Catalog is your app type
from pydantic import BaseModel
from reactifact import Application, Pipeline, RunConfig, RuntimeResources, step


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Catalog:
    def price(self, text: str) -> float:
        return 42.0


@step(reads=Question, produces=Answer)
def answer(question: Question, catalog: Catalog) -> Answer:
    return Answer(text=f"{question.text}: {catalog.price(question.text)}")


resources = RuntimeResources()
resources.register(Catalog, Catalog())

pipeline = Pipeline(seed_type=Question, answer_type=Answer).add([answer])
app = Application(pipeline, config=RunConfig(resources=resources))
result = app.run(Question(text="invoice 42"))
```

The same rule applies to tools:

```python
# not-run: illustrative — K8sClient is yours
from reactifact import RuntimeResources, tool


@tool
async def get_pod(name: str, k8s: K8sClient) -> dict:
    """Read one pod by name; `k8s` is injected, not a model argument."""
    return await k8s.get(name)


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

## Register once, resolve by type

```python
resources = RuntimeResources(llm=provider)
resources.register(Catalog, Catalog("prices.csv"))
resources.register(Policy, Policy.from_env())

app = Application(PIPELINE, config=RunConfig(resources=resources))
```

- `register(Type, instance)` keys by the type.
- `register(..., owned=True)` hands the lifetime to `RuntimeResources.aclose()`.
- `get(Type)` / `require(Type)` are the explicit lookups; injection is the
  normal path inside a step or tool.
- `ResourceKey[T]("primary")` is for two resources of the **same** type; use it
  with `register`/`require` rather than inventing a wrapper class.

An explicit registration wins over artifact resolution for that type. That is
why a pydantic settings object can be a resource while a pydantic `Question`
stays an artifact.

## Ambiguous types: `Inject` / `Depends`

Some classes look ambiguous (a dataclass, a protocol, a scalar-like service).
Mark the parameter explicitly:

```python
# not-run: illustrative
from typing import Annotated
from reactifact import Inject


@step(reads=Question, produces=Answer)
def answer(
    question: Question,
    settings: Annotated[Settings, Inject()],
) -> Answer:
    ...
```

`Depends()` is a FastAPI-style alias for `Inject()`; both are markers, not
provider callables. Steps and tools normally need no marker at all — a plain
class is already injected. `Inject` only makes the intent explicit when the type
would otherwise be ambiguous.

## Built-in collaborators

These are injected by type without registration:

| Parameter | What it is |
| --- | --- |
| `request: CurrentRequest` | the turn's read-only request mapping |
| `progress: Progress` | ephemeral status announcements |
| `human: Human` | ask/resume a human (`PendingQuestion`) |
| `outbox: Outbox` | record outbound side effects for post-commit delivery |
| `context: Context` | the artifact graph, when a typed input is not enough |

Prefer `CurrentRequest` over a module-global contextvar, and `Progress` over
printing from a step.

## Overrides in tests

```python
app.override(Catalog, FakeCatalog())
app.run(Question(text="invoice 42"))
```

`Application.override()` applies to `run`, `chat` and the transport adapters,
and wins over the registered resource. `TestChat` / `TestPipeline` expose the
same override surface. This is the supported alternative to monkeypatching a
module global.

## Ownership and cleanup

- A static `RunConfig.resources` instance is caller-owned unless the
  `Application` created it; close it at shutdown (`await app.aclose()` or
  `async with app:`).
- A `RunConfig.resources` factory gets a `ResourceContext` and owns each
  instance it returns. `Application`, `Chat` and `Daemon` close that per-run /
  per-turn instance automatically.
- For `owned=True` typed resources, `RuntimeResources.aclose()` closes them in
  reverse registration order before the LLM/embedder clients.

For tool-specific details (`ToolOutput`, retries, destructive tools, HITL),
read `reactifact-llm/references/tools.md`.
