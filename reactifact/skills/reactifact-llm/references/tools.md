# Tools and tool loops

A tool is an external operation with a JSON schema and an async implementation.
The model sees its name, description and non-injected parameters; tools are
typed, retryable, budgeted and traced.

## Defining a tool

```python
# not-run: illustrative
from pydantic import BaseModel
from reactifact import RetryPolicy, RuntimeResources, tool


class Pod(BaseModel):
    name: str
    status: str


@tool(retry=RetryPolicy(max_attempts=3, backoff=0.5), timeout=10)
async def get_pod(name: str, k8s: K8sClient) -> Pod:
    """Need one pod; `k8s` is injected, not sent to the model."""
    return Pod(name=await k8s.get(name), status="running")


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

- `@tool` decorates an `async def`; use `Tool`/`FunctionTool` when you need
  full control.
- A plain-class parameter (`K8sClient`) is **injected** from `RuntimeResources`,
  not part of the model schema. Use `Injected[T]` for pydantic/dataclass
  collaborators or `NewType` keys; see `reactifact/references/injection.md`.
- A Pydantic return lands in `ToolOutput.data` (the model sees JSON).
- `retry=` retries exceptions and `ToolError(retryable=True)`; `timeout=`
  bounds one attempt; `destructive=True` routes through HITL approval.
- `progress="..."` gives a localized progress template; the loop formats it
  with args and passes it through the resources redactor.
- `max_observation_chars=` caps the model-facing result per tool; return
  `ToolOutput(data=full, llm_text=compact)` or pass
  `@tool(compact_for_model=lambda data: ...)` to send only a compact view to the
  model while `ToolObservation.output/data/result` keep the full result.
  `llm_visible=False` / `internal=True` hides executor-only tools from models;
  `parallel_safe=False` / `concurrency_key=` control concurrent execution in
  `run_tool_loop`.
- Outside a loop call
  `execute_tool(get_pod, {"name": "web"}, resources=resources)`.

## Reactive tool agent on a Flow

`create_tool_agent` mounts a typed tool loop from an input port to an output
port. It reads the provider from `RuntimeResources`, executes tool calls, and
produces a `ToolAnswer` that a typed `finish` callable converts to your domain
artifact:

```python
# not-run: illustrative — Question/Answer are your models
from reactifact import Flow, tool
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer


@tool
async def lookup(query: str) -> str:
    """Look up a fact."""
    return f"fact:{query}"


async def build_answer(answer: ToolAnswer) -> Answer:
    return Answer(text=answer.text)


flow = Flow("agent")
question = flow.input(Question)
reply = create_tool_agent(
    flow,
    name="assistant",
    source=question,
    output=Answer,
    system="Use lookup before answering.",
    tools=[lookup],
    finish=build_answer,
    max_steps=4,
)
flow.output(reply)
```

Options:

| Option | Meaning |
| --- | --- |
| `hitl=True` | allow `PendingQuestion` asks and approval of destructive tools |
| `max_asks` / `max_approvals` | bounds for the HITL loop |
| `finish` | typed callable `Artifact[ToolAnswer] -> Output` (or `ToolAnswer -> Output`); mounted as a Flow node named `{name}:finish` |
| `finish=None` | return the loop's `ToolAnswer` port directly (requires `output=ToolAnswer`) |
| `max_steps` | loop bound on model/tool rounds |
| `temperature`, `max_tokens`, `priority`, `concurrency_limit`, `capabilities`, `retry`, `timeout` | runtime/policy options |

`create_tool_agent` packages the common case; `ToolAnswer.agent` carries the
agent name so the `finish` port only reacts to its own agent. Destructive tools
are never offered in blocking mode; in HITL mode the model must ask approval
(`PendingQuestion(kind=approve)`) before they execute. HITL mode also lets the
model ask clarifying questions (`kind=clarify`) instead of guessing.

## Plain tool loop inside a node

When you do not need reactive interruption or a separate finish node, use
`recipes.run_tool_loop` inside a typed node. It runs bounded native/JSON rounds,
executes calls in parallel, feeds observations back, nudges mandatory tools,
honours `Budget(max_tool_calls=..., max_seconds=..., max_tokens=...)`, and
returns a `ToolLoopResult`:

```python
# not-run: illustrative
from reactifact import Context
from reactifact.recipes import run_tool_loop


async def answer_question(context: Context, question: Question) -> Answer:
    result = await run_tool_loop(
        context,
        system="Use lookup before answering.",
        user=question.text,
        tools=[lookup],
        mandatory="lookup",
        max_rounds=6,
    )
    return Answer(text=result.text)
```

`on_tool_calls`, `on_tool_result`, `on_event` hooks report progress/streaming;
`max_observation_chars` truncates what goes back to the model while keeping the
full text in `result.observations`; `redact_tool_outputs=True` applies the
resources redactor. `keep_recent_observations=N` folds older tool messages into
short summaries (full observations stay in `result.observations`, emitting an
`observations_folded` event/decision). `deferred_tool_groups=` adds on-demand
`load_tools` (pass `tool_names=[...]` to activate only selected tools);
`ToolCatalog` adds `search_tools`/`invoke_tool`, lazy `resolver` groups and
per-round `tool_selector`/`ToolFilter`; `Tool.parallel_safe=False` and
`concurrency_key` serialize calls when needed. `None`/failed provider yields an
honest empty result, not a crash.

## Tool results and error handling

`execute_tool` returns a `ToolOutput` with `.ok`, `.text`, `.data`,
`.error`, `.error_info` (`ToolError(code, retryable, ...)`). A tool raising or
returning a retryable error is observed by the loop and reported back to the
model as text; authorization denial is not swallowed. Raw `Tool` arguments are
validated against `Tool.schema` before execution (invalid arguments return
`ToolError(code="BAD_ARGS")`), while `FunctionTool` validates through Pydantic
with the same error shape. Mark a tool `destructive=True` for side-effectful
operations that require human approval.

## MCP tools

MCP tools can be exposed through `reactifact.mcp` and used like local tools in
a `create_tool_agent` or `run_tool_loop`. `app.http()` remains the typed HTTP
transport; `/contracts` exposes the declared tool/flow surface.

## Testing tools

Use `ScenarioLab(flow.compile(...))` with `FakeLLM`/`ReplayLLM`; stub tool calls
with `lab.stub_tool(...)` and inject failures with `lab.fail(...)`. Assert on
`result.tools` and the produced artifacts. See the `reactifact-testing` skill.
