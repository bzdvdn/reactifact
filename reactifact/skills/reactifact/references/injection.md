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
from reactifact import Application, RunConfig, RuntimeResources
from reactifact._step import step
from reactifact._pipeline import Pipeline


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Catalog:
    def price(self, text: str) -> float:
        return 42.0


@step
def answer(question: Question, catalog: Catalog) -> Answer:
    return Answer(text=f"{question.text}: {catalog.price(question.text)}")


resources = RuntimeResources()
resources.register(Catalog, Catalog())

pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, answer, name="answer")
app = pipeline.to_application(config=RunConfig(resources=resources))
result = app.run(Question(text="invoice 42"))
```

The same rule applies to tools:

```python
# not-run: illustrative — K8sClient is yours
from reactifact import RuntimeResources, tool


@tool
async def get_pod(name: str, k8s: K8sClient) -> dict:
    """Need one pod by name; `k8s` is injected, not a model argument."""
    return await k8s.get(name)


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

## Recipe: add a dependency

1. Define the collaborator as a plain class/protocol (or a pydantic config).
2. Register it: `resources.register(Type, instance)`; use `owned=True` for
   closeables, and a `ResourceKey`/`NewType` when the type is not unique.
3. Annotate the step/tool parameter (table below).
4. Make it optional with `T | None` only when the code has a real fallback.
5. Static validation: a bare pydantic model is an **artifact**; use
   `Injected[T]` or pass `resource_types=[T]`.
6. Test with `execute_tool(..., resources=resources)` or
   `app.override(Type, fake)`.

| Need | Step parameter | Tool parameter |
| --- | --- | --- |
| unique class/protocol | `clock: Clock` | `clock: Clock` |
| pydantic/dataclass | `settings: Injected[Settings]` | `settings: Injected[Settings]` |
| two instances of a class/container | `NewType` + `Injected[Brand]` | same |
| list/callable/runtime key | `Annotated[T, KEY]` | same |
| several resources at once | `resources: RuntimeResources` + `require` | same |

## Register once, resolve by type

```python
resources = RuntimeResources(llm=provider)
resources.register(Catalog, Catalog("prices.csv"))
resources.register(Policy, Policy.from_env())

app = PIPELINE.to_application(config=RunConfig(resources=resources))
```

- `register(Type, instance)` keys by the type.
- `register(..., owned=True)` hands the lifetime to `RuntimeResources.aclose()`.
- `get(Type)` / `require(Type)` are the explicit lookups; injection is the
  normal path inside a step or tool.
- `ResourceKey[T]("primary")` (or a `NewType` brand, below) is for two
  resources of the **same** type; use it with `register`/`require` rather than
  inventing a wrapper class.

An explicit registration wins over artifact resolution for that type. That is
why a pydantic settings object can be a resource while a pydantic `Question`
stays an artifact.

## Keyed DI: `ResourceKey` in `Annotated`

A `ResourceKey` is a value, not a type, so it cannot be the annotation alone.
Put it in `Annotated[T, KEY]`:

```python
# not-run: illustrative
from collections.abc import Callable
from typing import Annotated

from reactifact import ResourceKey

PRIMARY = ResourceKey[TokenBudget]("primary")
ARCHIVE = ResourceKey[TokenBudget]("archive")
PROVIDERS = ResourceKey[list[DocumentProvider]]("providers")
FORMAT = ResourceKey[Callable[[str], str]]("format")

Primary = Annotated[TokenBudget, PRIMARY]
Providers = Annotated[list[DocumentProvider], PROVIDERS]
Formatter = Annotated[Callable[[str], str], FORMAT]

async def run(
    self,
    primary: Primary,
    providers: Providers,
    formatter: Formatter,
) -> ...:
    ...
```

Use it when:

- a protocol/callable/scalar is registered more than once, or the key is chosen
  at runtime;
- the value has no useful injectable type: `list[...]`, `Callable`, a protocol,
  a scalar.

For two instances of a concrete class or a container, a `NewType` brand is
usually shorter (see below). The keyed annotation remains the explicit form for
protocols, callables, and keys chosen at runtime.

`Annotated[T, KEY]` parameters are resources, not artifacts:

- they are not derived into typed inputs/`consumes`;
- they do not appear in contracts or a tool's JSON schema;
- an optional annotation (`Annotated[T | None, KEY]`) returns `None` when the
  key is absent; a required one raises `LookupError` at resolution.

Type-based injection stays the default; the keyed annotation is the explicit
override.

## Type-level keys: `NewType`

A `NewType` is a type, so it can be the key itself:

```python
# not-run: illustrative
from typing import NewType

Providers = NewType("Providers", list[DocumentProvider])

resources = RuntimeResources()
resources.register(Providers, providers)
```

```python
# step: a bare `NewType` is a service, like any class
async def run(self, providers: Providers) -> ...:
    ...

# tool: `Injected` keeps it out of the JSON schema
@tool
async def list_providers(providers: Injected[Providers]) -> str:
    ...
```

`NewType` works for concrete classes and containers (`list[...]`, `dict[...]`).
It does not work for `Callable[...]` or `Protocol` — mypy rejects those — so
they keep a `ResourceKey` in `Annotated[T, KEY]`.

Static validation treats `Injected[...]` and keyed parameters as resources,
not artifacts. A **bare pydantic model is still an artifact**: seed it with
`resource_types=[Settings]` or mark it `Injected[Settings]`.

## Several keyed values: `RuntimeResources`

When a step needs more than one keyed value, inject the resources object and
use `require` in the body:

```python
# not-run: illustrative
from reactifact import RuntimeResources
from reactifact._step import Step

class Build(Step):
    async def run(self, resources: RuntimeResources, ticket: Ticket) -> Brief:
        primary = resources.require(PRIMARY)
        providers = resources.require(PROVIDERS)
        ...
```

`RuntimeResources` is injected by type like any other built-in collaborator.
Prefer this for one-off/many-value access; prefer `Annotated[T, KEY]` when the
dependency should be explicit in the signature.

## Ambiguous types: `Injected` / `Inject` / `Depends`

Some classes look ambiguous (a dataclass, a protocol, a scalar-like service).
Mark the parameter explicitly:

```python
# not-run: illustrative
from reactifact import Injected


@step
def answer(
    question: Question,
    settings: Injected[Settings],
) -> Answer:
    ...
```

`Injected[T]` is the short generic form of `Annotated[T, Inject()]`.
`Depends()` is a FastAPI-style alias for `Inject()`; both are markers, not
provider callables. `Injected[T] | None` and `Injected[T | None]` are
equivalent: the marker is found through the optional union, and an absent
optional service is `None`. Steps and tools normally need no marker at all — a
plain class is already injected. `Injected` is required for pydantic/dataclass
collaborators in tools, for `NewType` keys in tools, and to keep a pydantic
service out of the step artifact contract.

## Built-in collaborators

These are injected by type without registration:

| Parameter | What it is |
| --- | --- |
| `request: CurrentRequest` | the turn's read-only request mapping |
| `progress: Progress` | ephemeral status announcements |
| `context: Context` | the artifact graph, when a typed input is not enough |

Prefer `CurrentRequest` over a module-global contextvar, and `Progress` over
printing from a step. HITL/outbox are not injected: return `Ask`/`Resume`/`Act`
from `reactifact.interaction`.

## Required vs optional services

A plain service annotation is **required**:

```python
async def run(self, llm: LLMProvider) -> Answer:
    ...
```

If the provider is not registered, the step raises `MissingResourceError`
before artifact resolution; it never receives a trigger artifact by accident.
Use `LLMProvider | None` only when the step has an explicit no-provider path:

```python
async def run(self, llm: LLMProvider | None) -> Answer:
    if llm is None:
        return deterministic_answer(...)
    ...
```

The same rule applies to keyed resources and ordinary clients/protocols:
required means early failure, `T | None` means an honest `None`.

## Overrides in tests

```python
app.override(Catalog, FakeCatalog())
app.run(Question(text="invoice 42"))
```

`Application.override()` applies to `run`, `chat` and the transport adapters,
and wins over the registered resource. `TestChat` / `TestPipeline` expose the
same override surface. This is the supported alternative to monkeypatching a
module global.

## App-wide vs per-turn resources

`RunConfig.resources` and `RunConfig.lifespan` are different ownership scopes,
not layers:

- `resources` — a `ResourcesSpec`: static `RuntimeResources`, a
  `ResourceContext -> RuntimeResources` factory, or a zero-arg factory. A factory
  owns and closes each per-run/per-turn instance.
- `lifespan` — one app-wide `RuntimeResources`, entered with `async with app`
  (or the FastAPI lifespan). It is not merged into a per-turn factory.

For a process-level service that must outlive turns, keep it in the transport
lifespan and capture it in the per-turn factory closure. Do not assign ad-hoc
attributes to `Chat`:

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    shared = KnowledgeResources()
    app.state.chat = build_assistant(shared)
    try:
        yield
    finally:
        await shared.aclose()


def build_assistant(shared: KnowledgeResources) -> Chat:
    app = build_application(
        resources=lambda _ctx: build_resources(shared=shared),
    )
    return app.chat(...)
```

`build_resources` still creates fresh per-turn clients; `shared` is closed once
by the transport lifespan. If you need true layered resources
(`app_resources` available inside a per-turn factory), that is a separate API
design, not an implicit behavior of `lifespan` + `resources`.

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
