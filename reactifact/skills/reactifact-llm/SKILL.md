---
name: reactifact-llm
description: Add and shape LLM nodes in reactifact — configure a provider, get structured output into a typed artifact, use llm_step and create_tool_agent for JSON/native tool loops and HITL, write prompts, and bound token/cost with a Budget. Use whenever a reactifact flow needs a model call, structured generation, tool calling, a system prompt, retries on bad JSON, or a per-turn token/cost limit, or when an LLM node is flaky, hallucinating, or over budget. Not for retrieval (`reactifact-rag`) or Flow port wiring (`reactifact-agents`).
---

# LLM nodes in reactifact

The LLM is a **resource**, not a framework. `RuntimeResources(llm=...)` provides
a provider-agnostic `LLMProvider`; deterministic code owns control flow, and the
model only does reasoning, its output validated into a typed artifact. Because
the provider is injectable, the whole flow runs with `FakeLLM` in tests.

```python
# not-run: illustrative — the zero-config demo path
from reactifact import Context, RuntimeResources

ctx = Context(resources=RuntimeResources.from_env())
```

The canonical settings path is `LLMSpec.from_mapping(settings, prefix="llm_")`
plus `build_required()` (or `build()` for an honest offline fallback).
Vendor factories (`openai_llm`, `anthropic_llm`, …) stay low-level. Details:
`references/providers.md`.

## Structured output → a typed artifact

`structured_llm` makes one call, parses JSON tolerantly, retries on failure, and
returns the schema instance or `None` (never a half-parsed dict):

```python
import asyncio
from pydantic import BaseModel
from reactifact import FakeLLM


class Sentiment(BaseModel):
    label: str


llm = FakeLLM('{"label": "positive"}')
result = asyncio.run(llm.structured(Sentiment, user="I love it"))
assert result is not None and result.label == "positive"
```

- `validate=Callable[[T], bool]` adds a **domain-rule** check (e.g. "the total
  must equal the sum of lines", "the cited id exists"); a rejection retries like
  a parse error, and `repair(invalid_or_None, last_reply) -> str` customises the
  retry instruction.
- `on_error(reason, exc)` reports *why* a `None` came back
  (`"no_provider"`, `"provider_error"`, `"parse_error"`, `"validation_error"`)
  without changing the `None` contract.
- `llm.structured_json(my_dict_schema, user=...)` is the same for a raw JSON
  Schema; `llm.reply(system=..., user=...)` returns plain text or `None`;
  `StructuredLLM(schema).call(llm, user)` is the reusable instance form.
  `structured_llm(llm, ...)`, `json_schema_llm(llm, ...)` and
  `llm_reply(llm, ...)` are the function equivalents. `response_format` maps
  to each provider's native schema (OpenAI-compatible `response_format`,
  Anthropic forced tool schema, Gemini `responseSchema`), and provider
  reasoning/thinking is returned separately on `LLMResponse.reasoning` /
  `LLMResponseChunk.reasoning` (not mixed into `text`).

## Structured generation on a Flow

Use `llm_step` to mount a typed input → structured LLM call → typed output
node. It derives a stable id, links `derived_from` by default, and returns
`None` when the provider is unavailable or the reply does not parse:

```python
from pydantic import BaseModel
from reactifact import FakeLLM, Flow, RuntimeResources
from reactifact.recipes import llm_step


class Question(BaseModel):
    text: str


class Sentiment(BaseModel):
    label: str


flow = Flow("classify")
question = flow.input(Question)
sentiment = llm_step(
    flow,
    source=question,
    output=Sentiment,
    system="Classify the sentiment as positive or negative.",
    prompt=lambda q: q.text,
    name="classify",
)
flow.output(sentiment)

result = flow.run(
    Question(text="I love it"),
    resources=RuntimeResources(llm=FakeLLM('{"label": "positive"}')),
)
assert result.latest(Sentiment).data.label == "positive"
```

For a custom node body (extra fetches, multiple model calls, deterministic
post-processing), take `context: Context` or an injected `LLMProvider` in a
plain typed Flow node and call `structured_llm`/`llm_reply` yourself.

## Tool calling

`create_tool_agent` mounts a typed tool loop from an input port to an output
port. It reads the provider from `RuntimeResources`, lets the model choose
tools, executes them, and produces a `ToolAnswer` which a typed `finish`
callable turns into your domain artifact:

```python
# not-run: illustrative — Question/Answer are your models
from reactifact import Flow, RuntimeResources, tool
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

- Pass `hitl=True` when destructive tools need approval or the model may ask
  clarifying questions (`PendingQuestion`); `max_asks=` and
  `max_approvals=` bound that loop. With `hitl=True`, pass `tool_policy=`
  (`DefaultToolPolicy` or a custom `ToolPolicy`) to bridge policy decisions
  into the HITL gate: `"approve"` creates a `PendingQuestion(kind=approve)`
  with policy code/reason in `notes`, `"deny"` becomes a model-facing blocked
  observation, and `"allow"` runs the call (including destructive tools the
  policy explicitly allows); each decision is recorded as `tool_policy` trace
  decision. `tool_policy` is rejected with `hitl=False`.
- `finish=None` returns the loop's `ToolAnswer` port directly and requires
  `output=ToolAnswer`.
- All model calls honour the turn `Budget`, the resources redactor and tracing.
- For a plain non-reactive loop inside a node use core `tools.ToolLoop` (or a
  subclass overriding hooks: `on_event`, `on_tool_result`, `guard_tool`,
  `compact_history`, `summarize_observation`, `fallback`, `redact_output`):
  bounded rounds, parallel calls, mandatory-tool nudges, observations,
  built-in native/DSML parsing (OpenAI, Anthropic `tool_use`, Gemini
  `functionCall`), `stream=True` deltas via typed `on_event(event)` objects,
  `TOOL_BLOCKED` guards, explicit `max_tool_calls=`, and
  `final_answer_on_budget=False` / `"last_text"` with `budget_source` +
  `last_assistant_text`; `await loop.run(context, user=...)`.
  `on_event` receives `ToolLoopEvent` dataclasses (`RoundStarted`,
  `ToolCallStarted`, `ToolResultReady`, `TextDelta`, `ToolCallDeltaEvent`,
  `ReasoningDelta`, `ObservationsFolded`, `FinalAnswer`, ...); `ToolLoop.run(
  ..., on_event=callback)` adds a per-run listener and `async for event in
  loop.iter_events(...)` streams the same typed events live. `ToolUse` /
  `create_tool_agent` accept `on_typed_event=` alongside legacy `on_event`.
  Final `text` never leaks tool markup (usable `fallback` or `""`).
  `recipes.run_tool_loop(...)` is the deprecated compatibility wrapper.
  Domain subclass example: `examples/tool_loop_policy.py`.
  `keep_recent_observations=` folds old tool messages, `deferred_tool_groups=`
  loads schemas on demand, `ToolCatalog` adds selective `load_tools`,
  `search_tools`/`invoke_tool` and per-round `tool_selector`/`ToolFilter`, and
  per-tool `parallel_safe`/`concurrency_key` control scheduling.
  `ToolLoop(history_max_tokens=N)` (or `TokenBudgetHistoryCompactor`) caps the
  whole transcript by estimated tokens, folding older message/tool-call groups
  into a bounded summary while keeping the newest groups intact;
  `ObservationStoreCompactor(..., max_tokens=N)` adds the same cap to inline
  observations. `tool_pacing=ToolPacing(max_concurrent=...,
  rate_limit=ToolRateLimit(...), per_tool_rate_limits=...,
  circuit_breaker=CircuitBreakerPolicy(...))` bounds concurrent tool calls,
  rate-limits attempts and returns a typed `CIRCUIT_OPEN` error observation
  when a tool's breaker is open.
  `tool_policy=` checks a declarative `ToolPolicy` (`DefaultToolPolicy` reads
  `destructive`/`requires_approval`/`mutating` and the `Context` authorizer)
  before `guard_tool`, recording each decision as a `tool_policy` trace
  decision; `policy_guard(policy)` adapts a policy to a guard hook. The same
  policy on `ToolUseHITL(tool_policy=...)` / `create_tool_agent(..., hitl=True,
  tool_policy=...)` routes `approve` to `PendingQuestion(kind=approve)`,
  `deny` to a blocked observation, and `allow` to execution.
- Keep huge tool results out of the prompt with the `ObservationStore` recipe
  (`reactifact.recipes`): `ObservationStore` protocol,
  `InMemoryObservationStore`, `ObservationStoreCompactor` (fold older tool
  messages to `obs://<id> — summary`, keep last N, optional `max_tokens=`
  estimated-token cap) and `make_observation_read_tool(store)` for paged reads.
  Wire the compactor through `compact_history`; nothing is hard-coded in
  `ToolLoop`. For reactive/chat memory use `add_token_budget_compactor` or
  `ChatMemory(max_tokens=..., summarize=..., summary_type=...)` from
  `reactifact.recipes`/`reactifact.chat`.
- Return `ToolOutput(data=full, llm_text=compact)` (or set
  `@tool(compact_for_model=..., max_observation_chars=...)`) so the model sees a
  compact result while full data stays in observations; `llm_visible=False` /
  `internal=True` hides executor-only tools.
- For a custom streaming loop use `tools.native.native_stream(...)` +
  `NativeStreamAccumulator` (or `ToolLoop(stream=True)` with typed
  `TextDelta`/`ToolCallDeltaEvent`/`ReasoningDelta` events): `LLMResponseChunk.tool_calls`
  carries `ToolCallDelta` fragments (OpenAI/DeepSeek `delta.tool_calls` and
  Anthropic/Gemini streaming calls), assembled into full `ToolCall`s; malformed
  arguments expose `ToolCall.parse_error`.
- Tools with `destructive=True` are never offered to the model in blocking mode;
  HITL mode asks before running them. Details: `references/tools.md`.

### Native vs JSON decisions

Structured decision loops use JSON by default. Provider-native `tool_calls`
(and DSML/textual markup) are parsed by `ToolLoop` by default, and
`ToolLoop` honours `context.resources.redactor`. For exact token estimates
pass any `TokenCounter`; `reactifact.token_counters` ships
`TiktokenTokenCounter`, `AnthropicTokenCounter`
(`/v1/messages/count_tokens`), `GeminiTokenCounter`
(`models/{model}:countTokens`), generic `HttpTokenCounter` and
`CachingTokenCounter` (all usable as `token_counter=` on
`ChatMemory`/`add_token_budget_compactor`/`TokenBudgetHistoryCompactor`/
`TokenBudgetContextBuilder`).

Give tools a localized progress template; the loop formats it with the args and
passes it through the redactor:

```python
# not-run: illustrative
@tool(progress="Смотрю настройки {service}")
async def kb_values(service: str) -> str:
    """Need deployment values."""
    ...
```

Tools are typed and dependency-injected, like nodes:

```python
# not-run: illustrative — Pod, K8sClient are your app types
from pydantic import BaseModel
from reactifact import RetryPolicy, RuntimeResources, tool


class Pod(BaseModel):
    name: str


@tool(retry=RetryPolicy(max_attempts=3, backoff=0.5), timeout=10)
async def get_pod(name: str, k8s: K8sClient) -> Pod:
    """Need one pod; `k8s` comes from RuntimeResources."""
    return Pod(name=await k8s.get(name))


resources = RuntimeResources()
resources.register(K8sClient, K8sClient())
```

- a parameter annotated with a plain class (`K8sClient`) is **injected**, not
  part of the model's JSON schema; register it with
  `resources.register(Type, instance)`;
- use `Injected[T]` (`Annotated[T, Inject()]`) when the type would otherwise
  be read as data — a pydantic/dataclass collaborator, or a `NewType` key;
- for a keyed value (same type twice, `list[...]`, `Callable`, a runtime key)
  put the `ResourceKey` in `Annotated[T, KEY]`; for duplicate concrete
  instances or containers prefer a `NewType` brand;
- a pydantic return value lands in `ToolOutput.data` (the model still sees JSON);
- `retry=` retries exceptions and `ToolError(retryable=True)`, `timeout=`
  bounds one attempt;
- outside a node, call
  `execute_tool(get_pod, {"name": "web"}, resources=resources)`.

## Prompts

`PromptTemplate("{question.text} — {k}")` renders declared `{var}` placeholders
strictly (`KeyError` on a missing variable) and exposes a stable `.hash`
(template + defaults) for drift detection; `.partial(**defaults)` makes a
variant and `required_variables` lists what is still needed.
`MessagesPrompt([(role, template), ...])` renders a chat sequence to
`list[Message]`, accepts reusable `PromptTemplate` rows and shared `defaults=`.
For a system/user call, `PromptPair(SYSTEM, USER).render(...)` returns a
`RenderedPrompt`; `**rendered.as_kwargs()` passes `system`, `user` and the
`prompt_hash` together. `PromptSequence([base, domain, safety])` joins several
system sections into the single system message these helpers send. To put a
placeholder inside a literal JSON object, double the object's outer braces:
`'{{"answer": "{answer}"}}'`.

## Bounding cost

Wrap a turn in a `Budget` on the app config:

```python
# not-run: illustrative
from reactifact import Budget, RunConfig

app = flow.compile(
    config=RunConfig(budget=Budget(max_tokens=20_000, max_cost=0.50))
)
result = app.run(seed)          # app.runtime(ctx) for a prepared context
```

Budgets bound **runs, iterations, seconds, tool calls, tokens and cost**; a
token/cost budget needs a `RuntimeResources.pricer` (there is no built-in price
table). The runtime stops the *next* node once the limit is crossed, so a turn
can overshoot by at most one call. `runtime.last_stats` reports what was used and
why it stopped (`RunOutcome`). `reactifact.cache.CachingLLM` dedupes identical
calls (exact match, no semantic cache) and `reactifact.routing.RouterLLM` adds
provider failover; both are ordinary `LLMProvider` wrappers.

**Sensitive prompts.** When a node handles PII or internal names, wrap the
provider in `reactifact.masking.MaskingLLM`: the model sees reversible
placeholders (`[[ORG:acme]]`, `[[EMAIL:…]]`) while the node still gets the
originals, and the wrapper adds its own placeholder hint so the prompt stays
about the task. Compose it **outside** the cache; see
`reactifact/references/trust-and-safety.md`.

## Failure modes to design for

- **Never trust free text.** Parse into a schema; `None` is a first-class
  outcome the flow handles (retry, fallback, or refuse) — not an exception.
- **Keep logic out of the prompt.** Ordering, counting, gating and math belong
  in Python; the model only judges/phrases.
- **Always provide a deterministic fallback** (or a no-LLM path) so tests and
  offline runs work.

## Where to look

- `references/providers.md` — provider factories, caching, failover, replay.
- `references/tools.md` — `@tool`, `Tool`, `ToolOutput`, tool loops.
- `reactifact/references/injection.md` — typed services,
  `Injected`/`NewType`/`ResourceKey`, overrides and ownership.
- `docs/en/providers.md`, `docs/en/recipes.md`, `docs/en/api.md`.
