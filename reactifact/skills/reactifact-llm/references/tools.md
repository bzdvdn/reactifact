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
  `ToolLoop`.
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
| `tool_policy` | with `hitl=True`, bridge a `ToolPolicy`: approve → approval question, deny → blocked observation, allow → run |
| `approval_schema` | with `hitl=True`, JSON Schema/Pydantic form attached to approval questions |
| `max_asks` / `max_approvals` | bounds for the HITL loop |
| `finish` | typed callable `Artifact[ToolAnswer] -> Output` (or `ToolAnswer -> Output`); mounted as a Flow node named `{name}:finish` |
| `finish=None` | return the loop's `ToolAnswer` port directly (requires `output=ToolAnswer`) |
| `max_steps` | loop bound on model/tool rounds |
| `temperature`, `max_tokens`, `priority`, `concurrency_limit`, `capabilities`, `retry`, `timeout` | runtime/policy options |

`create_tool_agent` packages the common case; `ToolAnswer.agent` carries the
agent name so the `finish` port only reacts to its own agent. Destructive tools
are never offered in blocking mode; in HITL mode the model must ask approval
(`PendingQuestion(kind=approve)`) before they execute, and `approval_schema=`
attaches a typed form. Pass `tool_policy=` with `hitl=True` to let a declarative
`ToolPolicy` own the gate: `"approve"` decisions create approval questions
(notes carry `policy`, `policy_action`, `policy_code`, `policy_reason`),
`"deny"` returns a blocked observation, and `"allow"` runs the call (including
destructive tools the policy explicitly allows); `hitl=False` rejects
`tool_policy`. HITL mode also lets the model ask clarifying questions
(`kind=clarify`) instead of guessing.

## Plain tool loop inside a node

When you do not need reactive interruption or a separate finish node, use
`ToolLoop` inside a typed node (or subclass it and override hooks). It runs
bounded native/JSON rounds, executes calls in parallel, feeds observations
back, nudges mandatory tools, honours
`Budget(max_tool_calls=..., max_seconds=..., max_tokens=...)`, and returns a
`ToolLoopResult`:

```python
# not-run: illustrative
from reactifact import Context
from reactifact.tools import ToolLoop


class MyLoop(ToolLoop):
    async def on_tool_result(self, observation):
        await store.save(observation)

    async def guard_tool(self, tool, call):
        return "approval required" if tool.destructive else None


async def answer_question(context: Context, question: Question) -> Answer:
    loop = MyLoop(
        system="Use lookup before answering.",
        tools=[lookup],
        mandatory="lookup",
        max_rounds=6,
    )
    result = await loop.run(context, user=question.text)
    return Answer(text=result.text)
```

Override hook methods as needed: `on_event`, `on_tool_result`, `guard_tool`,
`compact_history`, `summarize_observation`, `fallback`, `redact_output`.
Native `tool_calls` plus DSML/XML textual fallback are parsed by default;
malformed arguments fail early with `BAD_ARGS`. `on_event(event)` receives
typed `ToolLoopEvent` dataclasses (`RoundStarted`, `RoundEnded`,
`ToolCallsReady`, `TextDelta`, `ToolCallDeltaEvent`, `ReasoningDelta`,
`ToolCallStarted`, `ToolResultReady`, `ObservationsFolded`, `FinalAnswer`) with
`kind`/`to_payload()`/`to_dict()`; `stream=True` emits `TextDelta`,
`ToolCallDeltaEvent` and `ReasoningDelta` while each round still sees a complete
response. For a per-run listener pass `on_event=callback` to `run()`, or use
`async for event in loop.iter_events(...)`; `ToolUse(..., on_typed_event=...)`
and `create_tool_agent(..., on_typed_event=...)` expose the typed callback next
to the legacy `(name, payload)` `on_event`. Tool events carry `round`,
`call_id` and `target_tool`; deltas carry `round`/`index`/`call_id`. `guard_tool`
blocks calls with `TOOL_BLOCKED`; `compact_history` can rewrite history after
each round. `tool_policy=` adds a declarative `ToolPolicy` check before
`guard_tool`: `DefaultToolPolicy` uses `destructive`/`requires_approval`/
`mutating` metadata and the `Context` authorizer, returns
`ToolPolicyDecision(action="allow"|"deny"|"approve", reason=, code=, policy=)`,
and records a `tool_policy` trace decision per call; `policy_guard(policy)`
adapts a policy to a guard hook. Explicit `max_tool_calls=` overrides
`budget.max_tool_calls` (`0` executes no calls).
`final_answer_on_budget=False` skips the extra forced call on budget exhaustion,
while `"last_text"` returns `last_assistant_text`;
`ToolLoopResult.budget_source` reports `tool_calls`/`seconds`/`tokens`/`cost`.
`run_tool_loop(...)` is deprecated in favour of `ToolLoop` (it still emits a
`DeprecationWarning` and maps old callback kwargs to hooks). Final `text` never
contains tool markup: normal and forced finishes use a non-empty, markup-free
`fallback(...)` answer (`stop_reason="fallback"`), else return `""`. A runnable
domain subclass is in `examples/tool_loop_policy.py`; MCP tools plug into the
same `tools=` list.
`max_observation_chars` truncates what goes back to the model while keeping
the full text in `result.observations`; `redact_tool_outputs=True` applies the
resources redactor. `keep_recent_observations=N` folds older tool messages into
short summaries (`summarize_observation` customizes it); `history_max_tokens=`
(with `history_token_counter=`/`history_keep_recent=`/`history_summarize=`,
or `TokenBudgetHistoryCompactor` directly) bounds the whole transcript and
folds older tool-call groups into a summary message; `tool_pacing=ToolPacing`
bounds concurrency, rate-limits attempts and opens per-tool circuit breakers
(`CIRCUIT_OPEN` observation, `CircuitBreakerPolicy`). `deferred_tool_groups=`
adds on-demand `load_tools` (pass `tool_names=[...]` to activate only selected
tools); `ToolCatalog` adds `search_tools`/`invoke_tool`, lazy `resolver` groups
and per-round `tool_selector`/`ToolFilter`. `None`/failed provider yields an
honest empty result, not a crash.

For large outputs, the `ObservationStore` recipe in `reactifact.recipes`
(`ObservationStore`, `InMemoryObservationStore`, `ObservationStoreCompactor`,
`make_observation_read_tool`) stores observations and folds older tool messages
to `obs://<id> — summary` through `compact_history`; `max_tokens=` caps the
inline recent window by estimated tokens (`token_counter=`), and
`make_observation_read_tool` adds a paged read tool. For reactive memory use
`add_token_budget_compactor`; `ChatMemory(max_tokens=...)` selects it for chat.
It is opt-in composition, not core loop behavior.

## Streaming native tool calls

`LLMResponseChunk` carries optional `tool_calls` deltas (`ToolCallDelta`) and
`raw`; `OpenAICompatProvider.stream()` forwards OpenAI/DeepSeek
`delta.tool_calls`. For a custom agent loop use `native_stream` with the same
raw OpenAI-format messages as `native_complete`, and collect chunks with
`NativeStreamAccumulator`:

```python
# not-run: illustrative
from reactifact.tools.native import NativeStreamAccumulator, native_stream

messages = [{"role": "user", "content": question}]
accumulator = NativeStreamAccumulator()
async for chunk in native_stream(
    context, messages=messages, tools=[lookup], temperature=0.2
):
    if chunk.text:
        emit_text_delta(chunk.text)
    for delta in chunk.tool_calls:
        emit_tool_call_delta(delta)
    accumulator.feed(chunk)

response = accumulator.response()  # LLMResponse with raw tool_calls/usage
calls = accumulator.tool_calls()   # complete ToolCall list (args parsed)
for call in calls:
    if call.parse_error:
        send_observation(call.id, f"invalid JSON arguments: {call.parse_error}")
        continue
    output = await execute_tool(tools[call.name], call.args, resources=context.resources)
```

`ToolCallAccumulator` is the lower-level piece if you only need to assemble
`ToolCallDelta`s. Malformed streamed arguments keep the old `args={}` fallback
and surface `ToolCall.parse_error` for a targeted error observation.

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
a `create_tool_agent` or `ToolLoop`. `app.http()` remains the typed HTTP
transport; `/contracts` exposes the declared tool/flow surface.

For a long-lived server use `mcp_stdio_client` / `mcp_http_client` (yielding
`MCPClient`) instead of the one-shot `*_tools` helpers: `client.tools()` caches
the tool list, `refresh_tools()` re-lists after server changes, `attach(session)`
swaps a reconnected session and clears the cache, and `prefix=` namespaces local
names (`fs.read_file`) while calls keep the remote name. The same client exposes
`list_resources`/`list_resource_templates`/`read_resource` and
`list_prompts`/`get_prompt`.

## Testing tools

Use `ScenarioLab(flow.compile(...))` with `FakeLLM`/`ReplayLLM`; stub tool calls
with `lab.stub_tool(...)` and inject failures with `lab.fail(...)`. Assert on
`result.tools` and the produced artifacts. See the `reactifact-testing` skill.
