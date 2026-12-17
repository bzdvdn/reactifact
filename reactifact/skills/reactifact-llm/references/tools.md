# Tools reference

A `Tool` is a contract for "do this external operation". For an LLM agent it
also carries a JSON schema of its arguments, from which the model chooses the
operation and its args.

## Defining a tool

```python
# not-run: illustrative
from reactifact.tools import ToolOutput, tool


@tool
async def search(query: str) -> str:
    """Search the knowledge base for `query`."""
    return await lookup(query)


@tool(destructive=True)
async def send_email(to: str, body: str) -> ToolOutput:
    """Send an email (requires human approval)."""
    await smtp_send(to, body)
    return ToolOutput(text=f"sent to {to}")
```

- The JSON schema is derived from the function signature (`str`, `int`, model
  fields, defaults); the docstring becomes the description the model sees.
- A tool returns a `str`, a `dict`, a `ToolOutput`, or anything (stringified).
  A pydantic model return fills `ToolOutput.data` (and the model still sees its
  JSON); failure is `ToolOutput(error=...)` or an exception — not a crash.
- `destructive=True` routes the call through HITL approval in
  `ToolUseHITL`/`HITLToolGroup` (`PendingQuestion`), so a side effect waits for a
  human. Blocking `ToolUse`/`ToolUseGroup` excludes destructive tools from the
  model's tool set instead.

### Injected collaborators and policies

A parameter annotated with a plain class is a collaborator from
`RuntimeResources`, not a model argument — it is omitted from the schema:

```python
# not-run: illustrative
@tool(retry=RetryPolicy(max_attempts=3), timeout=10)
async def get_pod(name: str, k8s: K8sClient) -> Pod:
    return Pod(name=await k8s.get(name))


resources.register(K8sClient, K8sClient())
```

For a keyed value (same type twice, `list[...]`, `Callable`, a scalar), put the
`ResourceKey` in `Annotated[T, KEY]`; it is also omitted from the schema and
resolved from `RuntimeResources` by key:

```python
# not-run: illustrative
from typing import Annotated
from reactifact import ResourceKey

DOCUMENT_PROVIDERS = ResourceKey[list[DocumentProvider]]("document_providers")

@tool
async def search(
    query: str,
    providers: Annotated[list[DocumentProvider], DOCUMENT_PROVIDERS],
) -> str:
    return "\n".join(provider.fetch(query) for provider in providers)
```


A **pydantic model is an argument, not an injected collaborator** by default:
`settings: Settings | None` is sent to the model as a JSON object. Register the
`Settings` instance and mark the parameter explicitly:

```python
# not-run: illustrative
from reactifact import Injected

@tool
async def refresh(settings: Injected[Settings | None] = None) -> str:
    ...
```

`Injected[T]` is the short generic form of `Annotated[T, Inject()]`; it keeps
the parameter statically typed as `T`. The runtime resolves a registered model
inside a step, but static validation still treats a bare model as an artifact —
`Injected[Settings]` (or `resource_types=[Settings]`) is what keeps it a
resource. `Injected[T] | None` and `Injected[T | None]` are equivalent.

Use `Annotated[Settings, SETTINGS_KEY]` for a keyed service. A
`NewType` over a concrete class or container is the type-level alternative:
`Providers = NewType("Providers", list[DocumentProvider])` with
`providers: Injected[Providers]` (a bare `NewType` in a tool is still a model
argument). `NewType` cannot wrap `Callable`/`Protocol`; those keep
`Annotated[T, KEY]`.

The step-side reference has the full keyed/`RuntimeResources` guidance:
`reactifact/references/injection.md`.

For a custom native loop, `native_complete(source, ...)` accepts a `Context`,
`RuntimeResources`, an `LLMProvider` or `None`; only the provider is used.
`run_tool_loop` accepts the same source (plus `resources=` when it is a
provider or `None`) and remains the multi-round wrapper for history, budget and
announce/event streaming. `on_tool_result(observation)` receives the full
`ToolObservation` (`result`/`data`) per executed call; `on_event` adds
`round_end` with `finish_reason`, raw text and parsed tool names.
`ToolLoopResult.messages` is the OpenAI-format transcript: continue with
`run_tool_loop(..., messages=[*first.messages, ...])` instead of replaying
completed calls; ids are normalised per loop.

### Progress for tool calls

A tool can carry a localized progress template. The tool loop formats it with
the call arguments and sends it through `Progress`:

```python
# not-run: illustrative
@tool(progress="Looking at service {service}")
async def get_service(service: str) -> dict:
    """Need one service."""
    ...
```

- `{name}` placeholders are filled from the model's tool arguments.
- A missing/unknown placeholder falls back to `Calling tool '<name>'…`; it never
  fails the call.
- The formatted text goes through `RuntimeResources.redactor` before it reaches
  the UI.
- This applies to the tool loops (`ToolUse`/`NativeToolUse`/`ToolUseGroup`), not to
  quiet direct `execute_tool(...)` calls.

For a step-level status, inject `progress: Progress` and call
`progress("...")`; see `reactifact/references/injection.md`.

`retry=` retries an exception and a `ToolError(retryable=True)`; `timeout=`
bounds one attempt. `Injected[T]` marks an ambiguous collaborator
explicitly (a pydantic/dataclass service or a `NewType` key), and `ToolUse`
reports `ToolError.code`/`retryable` back to the model instead of a bare
message. `FunctionTool(fn, ...)` is the same without the decorator;
subclass `Tool` and implement `async execute(args) -> ToolOutput` when you need
full control, and set `schema` yourself. Outside a step, pass the resources
explicitly: `execute_tool(get_pod, {...}, resources=resources)`.

## ToolOutput

```python
# not-run: illustrative
ToolOutput(text="...", data={"rows": [...]}, error="")
```

`text` is what the model sees; `data` is structured payload for your code;
`error`, when set, marks the call failed (the loop still continues).

## Driving a tool loop

`ToolUseGroup` is the ready-made container. Set `system` and `tools`, or pass
a preconfigured `tool_step=ToolUse(...)`/`tool_step=ToolUseHITL(...)` when you
need its advanced hooks. Pass the domain trigger to
`pipeline.on(trigger, flow)`, not to the finish steps.
`follow_steps=[...]` names the post-tool finish phase (expanded as a separate
`:finish` agent that consumes `ToolAnswer`); `finish_on=[...]` adds extra
finish wake contracts, and `tool_on=[...]` adds tool-phase contracts. `name=` is
the display label; `tool_name=` names the tool step (and its
`ToolAnswer.agent` filter). `steps=` is not accepted. The model
calls tools until it produces a final answer. `max_steps` caps the
loop, `temperature`/`max_tokens` override provider defaults, and
`deferred_tool_groups` (list of `DeferredToolGroup`) keep a group of tools out
of the first steps' schema and reveal them later — a simple two-stage toolset.
This is JSON-mode `ToolUse` only: native/auto mode rejects deferred groups, and
`ToolUseHITL`/`HITLToolGroup` do not support them.

### Stable `ToolAnswer` ids

By default `ToolUse` creates `ToolAnswer` with a generated id. For
`KeyedCleanup` and idempotent retries, give the answer a stable address:

```python
from reactifact import ArtifactKey
from reactifact.tools.use import ToolAnswer

ToolAnswerKey = ArtifactKey(ToolAnswer, prefix="tool_answer", field="query_id")
step = ToolUse(..., answer_id=ToolAnswerKey)
# or custom:
step = ToolUse(..., answer_id_of=lambda trigger, qid: f"tool_answer:{qid}")
```

`answer_id` accepts an `ArtifactKey[ToolAnswer]` or a literal string; passing
both `answer_id` and `answer_id_of` raises `TypeError`. The write uses
`create_once`, so a
second run for the same `query_id` does not create a duplicate. To skip the
loop as well, pair it with `Select.idempotent(ToolAnswerKey)` or a guard.

`on_event(name, payload)` receives `round_start`, `tool_call`, `tool_result`
and `final`; `@tool(progress="...")` remains the per-call status text.

Wire the agent into an app through a `Pipeline` and `RunConfig`:

```python
# not-run: illustrative
from reactifact import Application, RunConfig, RuntimeResources
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact._group import ToolUseGroup

resources = RuntimeResources(llm=from_env())
resources.register(K8sClient, K8sClient())

flow = ToolUseGroup(system="Use search before answering.", tools=[search])
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.on(Question, flow)
app = pipeline.to_application(config=RunConfig(resources=resources))
```

`ToolUse` is the underlying blocking step (it produces `ToolAnswer`);
`ToolUseHITL` is the reactive variant that can pause for a human and produces
`ToolAnswer`/`Observation`/`PendingQuestion`. Their artifacts are ordinary
types you can consume downstream. In a `ToolUseGroup`/`HITLToolGroup` subclass put
steps that consume the final answer in `follow_steps=[...]`; the container
merges them with its internal tool step instead of replacing it.

## Human in the loop

```python
# not-run: illustrative
from reactifact._pipeline import Pipeline
from reactifact.consume import Consume
from reactifact._group import HITLToolGroup

assistant = HITLToolGroup(
    system="Ask a clarifying question when the request is ambiguous.",
    tools=[search],
)
pipeline.on(Question, assistant)
```

The model can emit `type:"ask"`, creating a `PendingQuestion`; the run pauses
and resumes when a human answers (`ToolUseHITL` consumes the resolved question).
This is the same `PendingQuestion` mechanism the destructive-tool gate uses.

## Exposing tools over MCP

`create_mcp_server` accepts both `@tool` functions and an app-as-tool. This is
the bridge from a local agent to Claude Desktop or another MCP client:

```python
# not-run: illustrative — needs the optional mcp extra
from reactifact.mcp import create_mcp_server

server = create_mcp_server([search], name="my-app")
await server.run_stdio_async()
```

A typed `Application` is also a tool; its MCP argument schema is the pipeline's
`seed_type`, and the result is the latest `answer_type`:

```python
# not-run: illustrative
from reactifact.mcp import create_mcp_server

server = create_mcp_server(
    [app.as_tool(name="ask", description="Ask the knowledge pipeline")],
    name="my-app",
)
```

`destructive=True` becomes the MCP destructive hint/signal; the same tool can
be used in a local `ToolUseGroup` loop without MCP. `app.http()` remains the typed
HTTP transport; MCP is a separate adapter over the same app.

## Testing tools

`reactifact.testing.ScenarioLab` records every call (`result.tools`), and can
fault or stub a tool for one run (`lab.fail("search", TimeoutError())`,
`lab.stub_tool("search", text="cached")`) with no monkeypatching. See the
`reactifact-testing` skill.
