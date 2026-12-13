# Providers reference

An `LLMProvider` is a small interface — `async complete(request) -> response`
and `stream(request)`. All providers live in `reactifact.providers`; the core
depends only on the contract, so no transport is imported until you build one.

## Canonical provider setup

Start from the scope, not the vendor.

**Settings-driven app: `LLMSpec`.**

```python
# not-run: illustrative
from reactifact.providers import LLMSpec

spec = LLMSpec.from_mapping(settings.model_dump(), prefix="llm_")
llm = spec.build_required()          # raises ProviderConfigError
# llm = spec.build()                 # None + on_error for offline fallback
```

`LLMSpec` owns provider selection, base URL, key/auth, proxy, retries, timeout
and token limits. `provider` is optional: OpenRouter/Ollama are inferred from
the base URL, everything else is OpenAI-compatible. `retry_backoff` sets the
base delay for the exponential retry schedule; `min_interval` paces call starts
and wraps the built provider in `PacedLLM`. `from_mapping` also accepts
`model_name`, `api_token` and `api_token_env` aliases. `describe()` is safe for
logs/doctor (never the key).

**Embeddings: `EmbeddingSpec`.**

```python
# not-run: illustrative
from reactifact.providers import EmbeddingSpec

embedder = EmbeddingSpec.from_mapping(
    settings.model_dump(), prefix="embedding_"
).build_required()
```

Providers: `openai`, `mistral`, `openrouter`, `together`, `fireworks`, `qwen`,
`nvidia`, or `custom` for any OpenAI-compatible `/embeddings` endpoint. It
shares `LLMSpec`'s fields and aliases, including `retry_backoff` and
`min_interval` (which wraps the result in `PacedEmbedder`).

**Zero-config demo: `RuntimeResources.from_env()`.**

```python
# not-run: illustrative
ctx = Context(resources=RuntimeResources.from_env())
```

It builds LLM/embedder/image when configured and leaves the rest `None`.

**Low-level: vendor factories.** Use these for tests, non-standard clients or
a provider argument `LLMSpec` does not expose:

| Kind | Factories |
| --- | --- |
| Hosted | `openai_llm`, `anthropic_llm`, `gemini_llm`, `openrouter_llm`, `azure_llm`, `groq_llm`, `mistral_llm`, `deepseek_llm`, `xai_llm`, `cerebras_llm`, `github_models_llm`, `nvidia_nim_llm`, `qwen_llm`, `perplexity_llm`, `fireworks_llm`, `together_llm`, `zai_llm` |
| Local | `ollama_llm` |
| Embeddings | `openai_embedder`, `mistral_embedder`, `qwen_embedder`, `nvidia_embedder`, `fireworks_embedder`, `together_embedder` |

`RuntimeResources(llm=..., embedder=...)` wires them. `resources.embedder` is an
`EmbeddingProvider`; `KnowledgePipeline` expects an `Embedder`, so wrap it with
`ProviderEmbedder(resources.embedder)` or use
`KnowledgePipeline.from_resources(resources, connector)` (see the
`reactifact-knowledge` skill).

## Resource lifetime

- **Application/daemon:** build one `RuntimeResources` at startup (or use
  `RuntimeResources.scope`/`RunConfig.lifespan`) and close it at shutdown.
- **Chat:** pass a factory as `RunConfig.resources`; `Chat` closes the
  per-turn resources after each turn.
- **Tests:** inject `FakeLLM`/`FakeEmbedder`; never touch env.

## Fakes for tests

```python
# not-run: illustrative
from reactifact import FakeLLM, FakeEmbedder

ctx = Context(resources=RuntimeResources(llm=FakeLLM('{"label": "ok"}'),
                                          embedder=FakeEmbedder(dim=8)))
```

`FakeLLM` returns a fixed string (deterministic); `FakeEmbedder` hashes text
into a fixed-dim vector. With these, an LLM-in-the-loop pipeline runs with no
network.

## Wrappers (compose like decorators)

| Wrapper | What it adds |
| --- | --- |
| `MaskingLLM(inner, detectors=..., policy=...)` | sends reversible placeholders instead of PII and restores the reply (`reactifact.masking`); compose it outside the cache. See `reactifact/references/trust-and-safety.md`. |
| `PacedLLM(inner, min_interval=...)`, `PacedEmbedder(inner, min_interval=...)` | space call starts for provider rate limits; `0` disables. `LLMSpec`/`EmbeddingSpec(min_interval=...)` apply them in `build()`. |
| `CachingLLM(inner, cache=...)` | exact-key response cache (`InMemoryCache`, or `KVCache(backend)` to persist). Not semantic. A hit is marked so `BudgetLLM` does not charge it. |
| `RouterLLM(providers, *, should_fallback=..., on_fallback=...)` | provider failover in declared order (`retryable_only` is a ready predicate; `on_fallback` hook). |
| `ReplayLLM(recording, mode="record"|"replay", inner=...)` | record/replay calls to JSONL; replay never hits the network and raises `ReplayMiss` on divergence. |
| `BudgetLLM(inner, tracker, *, pricer=...)` | counts tokens/cost per turn and enforces the budget. |

```python
# not-run: illustrative
from reactifact.cache import CachingLLM, InMemoryCache
from reactifact.routing import RouterLLM, retryable_only

llm = RouterLLM(
    [
        CachingLLM(openai_llm(model="gpt-4o-mini"), cache=InMemoryCache()),
        anthropic_llm(model="claude-sonnet-4-6"),
    ],
    should_fallback=retryable_only,
)
```

## Budget and pricing

`Budget(max_runs, max_iterations, max_seconds, max_tool_calls, max_tokens,
max_cost)`. Token/cost limits need a `RuntimeResources.pricer` (a `Pricer`); no
price table ships with the library, so pass your own. After a run,
`runtime.last_stats: RunStats` holds `runs`, `iterations`, `outcome`,
`duration`, `prompt_tokens`, `completion_tokens`, `cost`, `errors`.

## Messages and requests

`Message.system/user/assistant/tool(text)`, `LLMRequest(messages,
temperature, max_tokens, stop, response_format, headers, extra, prompt_hash)`,
`LLMResponse(text, raw, finish_reason, usage)`. Providers ignore `prompt_hash`;
the tracing `RecordingLLM` copies it onto the `LLMCall` so prompt drift is
visible in a trace.
