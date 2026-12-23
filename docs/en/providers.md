# Providers

Providers are *capabilities* — LLMs, embedders, image/speech/video models.
They live in `reactifact.providers`, never in the core package. The app wires the
ones it needs into `RuntimeResources`; the core communicates with them only
through narrow contracts (`LLMProvider`, `EmbeddingProvider`, …).

## Contracts

The core itself knows these contracts:

| Contract | Role |
| --- | --- |
| `LLMProvider` | text generation (`complete`, `stream`) |
| `EmbeddingProvider` | vector embeddings |
| `ImageProvider` | image generation |
| `SpeechProvider` / `TranscriberProvider` | TTS / STT |
| `VideoProvider` | text → video generation |

`LLMRequest` / `LLMResponse` / `LLMResponseChunk` and `Message` are the wire
types. `FakeLLM` and `FakeEmbedder` ship in `providers.fake` — deterministic
stand-ins so demos and tests run with no API keys.

## The canonical path

Three entry points, each for a different scope. Start with the first one that
matches; the vendor factories are the low-level escape hatch, not the default.

### Zero-config: `RuntimeResources.from_env()`

For demos, quickstarts and tests without a settings object:

```python
from reactifact import RunConfig, RuntimeResources

resources = RuntimeResources.from_env()
app = pipeline.to_application(config=RunConfig(resources=resources))
```

`from_env()` builds the LLM (`OPENROUTER_API_KEY` first, else an
OpenAI-compatible `OPENAI_BASE_URL`), the embedder and the image provider when
each is configured. Missing capabilities stay `None`, so the app keeps its
offline fallback. Pass `llm=`, `embedder=` or `images=` to override one slot.

### Settings-driven: `LLMSpec`

For a real app with a settings object, `LLMSpec` is the canonical chat-provider
configuration. It names the profile once, and one call turns it into a provider:

```python
from reactifact.providers import LLMSpec

spec = LLMSpec.from_mapping(settings.model_dump(), prefix="llm_")
llm = spec.build_required()          # raises ProviderConfigError
# llm = spec.build()                 # returns None for an honest offline mode
```

A settings model such as `llm_provider`, `llm_base_url`, `llm_model`,
`llm_api_key` (`SecretStr` works), `llm_timeout_seconds`, `llm_max_tokens`,
`llm_temperature`, `llm_proxy`, `llm_retry_attempts` and `llm_retry_backoff`
maps directly. `llm_model_name`, `llm_api_token` and `llm_api_token_env` are
accepted as aliases for the model/key fields (the canonical key wins). Empty
values mean "not configured" and return `None` from `from_mapping`.

`provider` is optional: `openrouter.ai` in the base URL selects OpenRouter,
`11434`/`ollama` selects Ollama, and everything else is an OpenAI-compatible
endpoint. Set `provider=` explicitly to override the inference.

`from_mapping()` returns `None` for a key-only profile (no provider/model/base
URL); `is_configured` asks the same profile question without building. `build()`
is the demo/offline contract: it returns `None` and reports the reason
through `on_error("missing_key" | "missing_base_url" | "unknown_provider" |
"build_error", exc)`. `build_required()` is the production contract: it raises
`ProviderConfigError` with `.reason` and the safe `.spec` description.
`describe()` returns provider/model/base URL, `configured`, `has_api_key`,
timeout, `retry_attempts`, `retry_backoff`, `min_interval`, max_tokens,
temperature and stream_usage — never the key. Only
`build()`/`build_required()` decide readiness.

```python
from reactifact.providers import LLMSpec

llm = LLMSpec(
    provider="openrouter",              # optional; inferred from base_url
    model="deepseek/deepseek-v4-flash",
    api_key_env="OPENROUTER_API_KEY",
    proxy="http://proxy:3128",
    temperature=0.0,
    max_tokens=2048,
).build(
    on_error=lambda reason, exc: print("llm unavailable:", reason),
)
```

### Low-level: env helpers and vendor factories

`llm_from_env()`/`from_env()` and the explicit factories remain public for
demos, tests and integrations that need a vendor-specific argument:

```python
from reactifact.providers import from_env, openai_llm, openrouter_llm

llm = from_env(max_tokens=2048)          # OpenRouter, else local OpenAI, else None
llm = openai_llm(model="gpt-4o-mini")    # explicit vendor factory
```

`from_env()` is a shortcut for the common two-branch demo default, not a
settings layer. If you need `LLMSpec`-style strictness or a non-OpenAI vendor,
use `LLMSpec`.

## Resources and lifetimes

The provider profile is independent from resource ownership. Pick the scope:

| Scope | Shape | Who closes |
| --- | --- | --- |
| app-wide (`Application`, daemon) | one `RuntimeResources`, built at startup | `RuntimeResources.scope(...)` / `RunConfig.lifespan` / your shutdown |
| per-turn (`Chat`) | `RunConfig(resources=lambda ctx: build_resources(settings, ctx))` | `Chat` closes the factory-built resources after the turn |
| tests | `FakeLLM`/`FakeEmbedder` in `RuntimeResources` | the test |

For an app-wide profile, build once and keep it for the process:

```python
from contextlib import asynccontextmanager

from reactifact import RunConfig, RuntimeResources
from reactifact.providers import LLMSpec, embedder_from_env


def build_resources(settings) -> RuntimeResources:
    spec = LLMSpec.from_mapping(settings.model_dump(), prefix="llm_")
    return RuntimeResources(
        llm=spec.build_required() if spec is not None else None,
        embedder=embedder_from_env(),
    )


@asynccontextmanager
async def lifespan():
    async with RuntimeResources.scope(lambda: build_resources(settings)) as resources:
        yield resources


app = pipeline.to_application(config=RunConfig(lifespan=lifespan, traces=True))
```

For `Chat`, use a zero-argument factory (or one taking `ResourceContext`) as
`config.resources`; the per-turn resources are closed after each turn.

## LLMSpec reference

- `provider` covers every chat factory: `openai`, `openrouter`, `anthropic`,
  `gemini`, `azure`, `ollama`, `cerebras`, `deepseek`, `fireworks`,
  `github-models`, `groq`, `mistral`, `nvidia`, `perplexity`, `qwen`, `together`,
  `xai`, `zai`, plus `openai-compatible`/`compatible`/`local`/`vllm`/`lmstudio`
  and `custom`. Aliases: `claude`, `google`, `github`, `nvidia-nim`.
- Provider-native defaults stay in the factory: OpenRouter fast mode
  (`reasoning` disabled), Anthropic `x-api-key`/raw-key and 4096 tokens, Gemini
  `x-goog-api-key`, vendored OpenAI-compatible auth env vars, `ollama` without a
  key. Set `auth_header`/`auth_scheme` only to override; `raw_key=True` sends the
  key without a scheme.
- `azure` maps `base_url` to the resource endpoint and `model` to the
  deployment; `ollama` builds without a key. `openai-compatible` requires
  `base_url`.
- `api_key` is excluded from `repr`; `api_key_env` names the variable. An
  explicit `api_key`/`api_key_env` never silently falls back to the provider's
  conventional env var.
- `allow_anonymous=True` covers a local endpoint with no auth (Ollama, vLLM,
  LM Studio). It is explicit: a missing key is a configuration outcome, not a
  silent unauthenticated run.
- `extra_headers`/`extra_body`/`stream_usage` are passed only to providers that
  accept them (native Anthropic/Gemini APIs differ); the rest of the fields are
  common.
- `from_mapping(mapping, prefix=...)` accepts the dataclass field names,
  `timeout_seconds` as an alias for `timeout`, and `SecretStr` values.
  `from_env(prefix="REACTIFACT_LLM_")` reads the same keys from the environment.

## Embeddings

`EmbeddingSpec` is the same settings-shaped contract for `/embeddings`:
`openai`, `mistral`, `openrouter`, `together`, `fireworks`, `qwen`, `nvidia`,
plus a custom OpenAI-compatible endpoint (`custom` / `openai-compatible`).

```python
from reactifact.providers import EmbeddingSpec

embedder = EmbeddingSpec.from_mapping(
    settings.model_dump(), prefix="embedding_"
).build_required()
resources = RuntimeResources(llm=llm, embedder=embedder)
```

It shares the `LLMSpec` shape: optional `provider` inferred from the base URL,
`api_key`/`api_key_env` (SecretStr works), `proxy`, `timeout`,
`retry_attempts`, auth overrides and `allow_anonymous` for a local endpoint.
`build()` returns `None` + `on_error`; `build_required()` raises
`ProviderConfigError`; `describe()` adds `configured`, `has_api_key`, timeout and
retry_attempts and is credential-free. Leave the whole
`embedding_*` profile empty to keep `embedder=None` and use a lexical fallback.

## Chat providers

### Pacing and retry backoff

Rate limits belong to the provider, not to the layer that batches work.
`min_interval` spaces the **starts** of calls and wraps the built provider in
`PacedLLM`/`PacedEmbedder`:

```python
from reactifact.providers import PacedEmbedder

embedder = PacedEmbedder(inner, min_interval=1.0)
# or through the spec: EmbeddingSpec(..., min_interval=1.0).build()
```

`0` (the default) is a true pass-through. Concurrent calls are still allowed;
only their start times are staggered. One OpenAI-compatible `embed()` is one
HTTP request, so this is the request interval. Retries keep their own backoff:
`retry_backoff` (default `0.5` s) is the base delay for `retry_attempts`'
exponential schedule.

`OpenAICompatProvider` is the generic OpenAI-compatible client and is the
backing for the vendor factories. It supports:

- `api_base` / custom `proxy` (base URL) and `auth_scheme`/`auth_header`.
- `_network_knobs` — proxy/auth header/auth scheme resolved from
  `<PREFIX>_PROXY`/`<PREFIX>_AUTH_HEADER`/`<PREFIX>_AUTH_SCHEME` or explicit
  overrides.
- `retry_attempts` (default `3`) — 408/429 and all 5xx plus transport errors
  (connection reset, timeout) retry with jittered exponential backoff;
  non-retryable 4xx never retries. `retry_backoff` (default `0.5` s) is the
  base delay; `Retry-After` (seconds or HTTP-date) overrides it for that retry
  (capped at 60 s). Applies to `complete()`, media calls, and to `stream()`
  only until the first chunk is yielded — after that a restart would duplicate
  already-consumed text, so the error propagates; see
  [Reliability](#reliability) below.
- `stream` for token-wise `LLMResponseChunk`s. Terminal chunks carry
  `finish_reason` and, when the provider reports it, `usage`.
- `LLMRequest.headers` are merged into the per-call HTTP headers (overriding
  provider defaults) by `OpenAICompatProvider`, `AnthropicProvider` and
  `GeminiProvider`; `LLMRequest.extra` forwards provider-specific payload
  fields (with `model` still acting as the model override).
- Native tool calling (`native_complete`, `ToolLoop`,
  `ToolUse(mode="native")`) works across OpenAI-compatible `tools`/`tool_calls`,
  Anthropic Messages `tool_use`/`tool_result` blocks, and Gemini
  `functionCall`/`functionResponse` parts (including streaming deltas), plus
  textual DSML/Hermes fallback.
- Reasoning/thinking stays separate from the answer: Anthropic `thinking`
  blocks, Gemini `thought` parts and OpenAI-compatible
  `reasoning_content`/`reasoning` populate `LLMResponse.reasoning` (and
  streamed `LLMResponseChunk.reasoning`). `RecordingLLM` records it as
  `LLMCall.reasoning`, `MaskingLLM` restores placeholders in it, and
  `ToolLoop(stream=True)` emits `ReasoningDelta` events. Usage counts and the
  provider's `finish_reason`/`stop_reason` are preserved consistently,
  including terminal stream chunks.
- Structured output maps `response_format` to each provider's native schema:
  Anthropic adds a forced `tool_use` tool with the JSON Schema and parses its
  input JSON; Gemini sets `response_mime_type: application/json` plus
  `responseSchema`; OpenAI-compatible forwards `response_format`.
  `structured_llm`/`json_schema_llm` therefore work across Anthropic, Gemini
  and OpenAI-compatible providers, not just OpenAI.

11 of the vendor `*_llm` factories below (Cerebras, DeepSeek, Fireworks,
GitHub Models, Groq, NVIDIA NIM, Perplexity, Qwen, Together, xAI, z.ai) are
generated from one `_openai_compat_llm(env_prefix=..., default_model=...,
default_base_url=...)` factory-builder — each vendor module is a 3-line
config, not a hand-copied function.

| Factory | Vendor |
| --- | --- |
| `openai_llm` / `openai_embedder` | OpenAI |
| `anthropic_llm` | Anthropic |
| `mistral_llm` / `mistral_embedder` | Mistral |
| `deepseek_llm` | DeepSeek |
| `openrouter_llm` / `openrouter_embedder` / `openrouter_speech` | OpenRouter (multi-vendor: chat, images, video, embeddings, TTS — not STT, see below) |
| `groq_llm` / `groq_transcriber` | Groq (fast inference; Whisper STT) |
| `xai_llm` | xAI (`grok`) |
| `together_llm` / `together_embedder` | Together AI |
| `fireworks_llm` / `fireworks_embedder` | Fireworks |
| `azure_llm` | Azure OpenAI |
| `cerebras_llm` | Cerebras (fast inference) |
| `github_models_llm` | GitHub Models |
| `qwen_llm` / `qwen_embedder` | Qwen/百炼 (DashScope) |
| `nvidia_nim_llm` / `nvidia_embedder` | NVIDIA NIM |
| `perplexity_llm` | Perplexity |
| `zai_llm` | Z.ai |
| `ollama_llm` | local Ollama |
| `gemini_llm` | Google Gemini (`GeminiProvider`) |

Every embedder/speech/transcriber factory above is verified against that
vendor's own docs, not assumed from "OpenAI-compatible chat" — some
capabilities that look like they should exist don't, in an API-compatible
shape. One concrete example: OpenRouter's `/audio/transcriptions` (STT) takes
a base64-JSON body, not the multipart file upload `OpenAICompatTranscriber`
(and every other transcriber here) expects — a real API difference, so there
is deliberately no `openrouter_transcriber`.

## Image, speech, video

| Capability | Providers |
| --- | --- |
| Image | `OpenAICompatImageProvider` (any image API), `OpenRouterImageProvider`, `GeminiImageProvider`, `gemini_image`, `image_from_env` |
| Embeddings | `OpenAICompatEmbedder`, `openai_embedder`, `mistral_embedder`, `openrouter_embedder`, `together_embedder`, `fireworks_embedder`, `qwen_embedder`, `nvidia_embedder`, `embedder_from_env` |
| Speech (TTS) | `OpenAICompatSpeech`, `openrouter_speech`, `speech_from_env` |
| Speech (STT) | `OpenAICompatTranscriber`, `groq_transcriber`, `transcriber_from_env` |
| Video | `SoraVideoProvider`, `RunwayVideoProvider`, `LumaVideoProvider`, `OpenRouterVideoProvider`, `video_from_env` — `generate()`/`fetch()`/`download()` all retry (same policy as chat); `poll()` itself tolerates a `fetch()` that still fails after its own retry and keeps polling until `timeout`, rather than abandoning a multi-minute job over one bad network moment |

Each `*_from_env` accepts `**overrides` so you can inject config in tests without
setting environment variables.

## .env reference (examples)

Every demo ships an `.env.example`; a typical one for a chat model looks like:

```dotenv
# model selection (the *_from_env factories read these)
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-...
OPENROUTER_MODEL=deepseek/deepseek-chat

# optional
EMBEDDING_PROVIDER=mistral
MISTRAL_API_KEY=...
IMAGE_PROVIDER=openrouter
IMAGE_MODEL=google/gemini-2.0-flash-exp:free
```

## Reliability

**Retries.** Every provider (`OpenAICompatProvider`/`Embedder`, `AnthropicProvider`,
`GeminiProvider`, `OpenAICompatImageProvider`, `OpenAICompatSpeech`/
`Transcriber`, all four video providers) takes `retry_attempts` (default `3`)
and retries 408, 429 and all 5xx plus transport errors with jittered
exponential backoff via `reactifact.providers._retry.with_retry`; a numeric or
HTTP-date `Retry-After` header overrides the delay for that retry (capped at
60 s). Non-retryable 4xx (auth/bad request) never retries, since retrying a
misconfiguration just delays the real error. Pass `retry_attempts=1` to
disable. Streaming calls use `with_stream_retry`: transient failures before
the first chunk retry; after a chunk reaches the caller the error propagates.

**Failover.** `RouterLLM([primary, secondary, …])` calls providers in order and
falls back on failure — a provider outage, a rate limit, or a missing key while
another provider works. Any exception falls back by default; `should_fallback=`
narrows it (e.g. `retryable_only` skips a 4xx, which would repeat everywhere).
`stream()` also fails over when a provider fails before yielding its first
chunk; a failure after a chunk was delivered propagates (a mid-stream fallback
cannot replay the prefix). An `on_fallback(provider, exc)` callback fires before
moving on.

**Exact cache.** `CachingLLM(provider)` keys every `complete()` by the whole
request (model, messages, temperature, …) and answers a repeat without calling
the provider — no tokens, no latency; `cache=KVCache(FileKVBackend(…))` makes it
survive restarts. A hit is marked (`raw={"reactifact_cache": "hit"}`) and
`BudgetLLM` does **not** charge it. Deliberately not semantic (an approximate
match would answer a different question), and `stream()` is not cached.

```python
from reactifact.cache import CachingLLM, KVCache
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.routing import RouterLLM, retryable_only

resources.llm = CachingLLM(                     # cache outermost
    RouterLLM([openrouter_llm(), groq_llm()],   # failover in the middle
              should_fallback=retryable_only),
    cache=KVCache(SQLiteKVBackend("llm-cache.db")),
)
```

**Prompt masking.** `reactifact.masking.MaskingLLM` wraps a provider and sends
typed placeholders (`[[EMAIL:…]]`) instead of PII or dictionary terms, then
restores them in the reply; see
[Trust & safety](safety.md). Put it **outside** the cache, so
the cache key holds placeholders rather than originals.

**HTTP client lifecycle.** Every provider opens an `httpx.AsyncClient` lazily
and owns it — nothing in the runtime closes it for you. Call
`await resources.aclose()` (`RuntimeResources`) yourself at real shutdown (a
FastAPI `lifespan`, or the end of a script):

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await resources.aclose()

app = FastAPI(lifespan=lifespan)
```

The one exception is a **callable** `RunConfig.resources` (e.g.
`resources=lambda ctx: build_resources(ctx)`): a fresh `RuntimeResources` — and
typically a fresh provider + HTTP client — is built on every turn, so `Chat`
closes it after that turn itself; nothing else will ever reference that
instance again. A plain (non-callable) `RunConfig.resources` instance is left
alone — it must outlive the turn.

## Temperature & max_tokens — provider defaults, per-call overrides

`temperature` and `max_tokens` are **provider-level defaults**, overridable per
call. A `None` at both levels means the field is omitted from the request and
the API applies its own default.

```python
from reactifact.providers import openai_llm, openrouter_llm

# provider default for every request made through it
llm = openai_llm(model="gpt-4o-mini", temperature=0.7, max_tokens=2048)
```

Per-call overrides win (e.g. a deterministic extractor that must not wander):

```python
body = await structured_llm(llm, schema=AnswerBody, user=text, temperature=0.0)
```

Resolution order: **call → provider → omit the field**. The same applies to
`llm_reply`, `create_tool_agent`, tool loops (`temperature`/`max_tokens`
class attributes, `None` = provider default), and to the image provider
(`n`/`size`/`quality` defaults in the constructor, per-call override via
`generate(prompt, size=...)`). Anthropic always sends `max_tokens` (the API
requires it) — default `4096`, change it in the constructor.

## Deterministic demo mode

When no LLM is configured (`llm_from_env()` returns `None` and no fallback is
set), demos switch to deterministic behavior: canned options, fallback plans,
rule-based summarizing (§68). The rule is strict: a configured model that
*returns nothing usable* is reported honestly (never silently substituted with
stubs); the deterministic fallback is only for "no model at all" mode.