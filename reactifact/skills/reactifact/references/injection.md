# Typed resources and injection

`RuntimeResources` is the dependency bag for providers, clients, sources,
metrics, authorization, redaction and budgets. Services are injected into node
callables and tools by annotation.

## Registering resources

```python
# not-run: illustrative — K8sClient is your app type
from reactifact import RuntimeResources, tool

resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

`resources.register(Type, instance)` makes a plain class/protocol service
available by type. `ResourceContext`/factory configs can build fresh per-run or
per-session instances; see `application.md`.

## Injecting into Flow nodes

```python
# not-run: illustrative
async def inspect(question: Question, llm: LLMProvider | None) -> Answer:
    if llm is None:
        return Answer(text="offline")
    ...
```

Annotate a node parameter with the resource type (for example an `LLMProvider`,
client or source). A plain class/protocol annotation is resolved as a service;
a Pydantic model annotation is an artifact input. When a node needs several
services or a resource bag, take `context: Context` and read
`context.resources`.

## `Injected[T]`, `NewType` and `ResourceKey`

- A plain class/protocol annotation is injected automatically.
- Use `Injected[T]` (`Annotated[T, Inject()]`) when a Pydantic/dataclass
  collaborator would otherwise look like an artifact, or for a `NewType` key.
- For duplicate concrete instances or containers (`list[DocProvider]`,
  `Callable`, a runtime key), wrap the key in `Annotated[T, KEY]` or a
  `NewType` brand; `Injected[Brand]` works in tools and `Brand` resolves in
  nodes.
- A bare Pydantic model is still an artifact: if it is only configuration,
  pass it via an explicit resource key/`Injected[Settings]` or declare it in
  `resource_types` during validation.

```python
# not-run: illustrative
from typing import Annotated, NewType
from reactifact import Inject, tool

Providers = NewType("Providers", list[DocProvider])
SettingsKey = ResourceKey("settings", Settings)


@tool
async def search(
    query: str,
    providers: Injected[Providers],
    settings: Annotated[Settings, SettingsKey],
) -> str:
    ...
```

## Tools

Tool parameters annotated with plain service classes are injected and are not
part of the JSON schema sent to the model. Use `Injected[T]`/`Annotated[T, KEY]`
when the type would otherwise be interpreted as data. `@tool` returns Pydantic
payloads in `ToolOutput.data`.

## Requests, progress and secrets

- `CurrentRequest` is a read-only mapping of `Runtime.arun(request=...)`; use it
  for per-request metadata instead of globals.
- Progress/status announcements go through `context.announce(...)` inside a
  node; they are UI events, never committed artifacts.
- Store secrets in environment/config, load them in resource factories; never
  embed them in artifact models or prompts. Wrap providers in
  `reactifact.masking.MaskingLLM` for PII-sensitive flows.
