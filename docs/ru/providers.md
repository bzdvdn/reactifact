# Провайдеры

Провайдеры — это *способности*: LLM, эмбеддеры, модели изображений/речи/видео.
Они живут в `reactifact.providers`, не в ядре. Приложение подключает нужные в
`RuntimeResources`; ядро общается с ними только через узкие контракты
(`LLMProvider`, `EmbeddingProvider`, …).

## Контракты

Ядро знает эти контракты:

| Контракт | Роль |
| --- | --- |
| `LLMProvider` | генерация текста (`complete`, `stream`) |
| `EmbeddingProvider` | векторные эмбеддинги |
| `ImageProvider` | генерация изображений |
| `SpeechProvider` / `TranscriberProvider` | TTS / STT |
| `VideoProvider` | генерация видео из текста |

`LLMRequest` / `LLMResponse` / `LLMResponseChunk` и `Message` — проводные типы.
`FakeLLM` и `FakeEmbedder` живут в `providers.fake` — детерминированные заглушки,
чтобы демо и тесты работали без ключей API.

## Канонический путь

Три входа — для разного масштаба. Начинайте с первого подходящего; вендорные
фабрики — низкоуровневый escape hatch, а не дефолт.

### Zero-config: `RuntimeResources.from_env()`

Для демо, quickstart и тестов без settings-объекта:

```python
from reactifact import RunConfig, RuntimeResources

resources = RuntimeResources.from_env()
app = pipeline.to_application(config=RunConfig(resources=resources))
```

`from_env()` собирает LLM (`OPENROUTER_API_KEY`, иначе OpenAI-compatible
`OPENAI_BASE_URL`), embedder и image, если они сконфигурированы. Отсутствующие
capabilities остаются `None`, поэтому приложение сохраняет offline-fallback.
`llm=`, `embedder=` или `images=` переопределяют один слот.

### Settings-driven: `LLMSpec`

Для приложения с settings `LLMSpec` — каноническая конфигурация chat-провайдера:

```python
from reactifact.providers import LLMSpec

spec = LLMSpec.from_mapping(settings.model_dump(), prefix="llm_")
llm = spec.build_required()          # бросает ProviderConfigError
# llm = spec.build()                 # None для честного offline-режима
```

Поля settings `llm_provider`, `llm_base_url`, `llm_model`, `llm_api_key`
(`SecretStr` поддерживается), `llm_timeout_seconds`, `llm_max_tokens`,
`llm_temperature`, `llm_proxy`, `llm_retry_attempts` и `llm_retry_backoff`
отображаются напрямую. `llm_model_name`, `llm_api_token` и `llm_api_token_env`
принимаются как алиасы полей модели/ключа (каноническое имя выигрывает).
Пустые значения означают «не настроено», и `from_mapping` возвращает `None`.

`provider` опционален: `openrouter.ai` в base URL выбирает OpenRouter,
`11434`/`ollama` — Ollama, остальное — OpenAI-compatible endpoint. Явный
`provider=` переопределяет inference.

`from_mapping()` возвращает `None` для профиля только с ключом (нет provider/model/base URL); `is_configured` отвечает на тот же вопрос без сборки. `build()` — demo/offline-контракт: возвращает `None` и сообщает причину через
`on_error("missing_key" | "missing_base_url" | "unknown_provider" |
"build_error", exc)`. `build_required()` — production-контракт: бросает
`ProviderConfigError` с `.reason` и безопасным `.spec`. `describe()` отдаёт
provider/model/base URL, `configured`, `has_api_key`, timeout, `retry_attempts`,
`retry_backoff`, `min_interval`, max_tokens, temperature и stream_usage — никогда
сам ключ. Готовность определяют только `build()`/`build_required()`.

```python
from reactifact.providers import LLMSpec

llm = LLMSpec(
    provider="openrouter",              # опционально; выводится из base_url
    model="deepseek/deepseek-v4-flash",
    api_key_env="OPENROUTER_API_KEY",
    proxy="http://proxy:3128",
    temperature=0.0,
    max_tokens=2048,
).build(
    on_error=lambda reason, exc: print("llm недоступен:", reason),
)
```

### Low-level: env-хелперы и вендорные фабрики

`llm_from_env()`/`from_env()` и явные фабрики остаются публичными для демо,
тестов и интеграций, которым нужен вендорный аргумент:

```python
from reactifact.providers import from_env, openai_llm, openrouter_llm

llm = from_env(max_tokens=2048)          # OpenRouter, иначе локальный OpenAI, иначе None
llm = openai_llm(model="gpt-4o-mini")    # явная вендорная фабрика
```

`from_env()` — shortcut для типового demo-дефолта, не settings-слой. Нужна
строгость `LLMSpec` или не-OpenAI вендор — используйте `LLMSpec`.

## Ресурсы и lifetime

Профиль провайдера не определяет владение ресурсами. Выберите scope:

| Scope | Форма | Кто закрывает |
| --- | --- | --- |
| app-wide (`Application`, daemon) | один `RuntimeResources`, собранный на старте | `RuntimeResources.scope(...)` / `RunConfig.lifespan` / ваш shutdown |
| per-turn (`Chat`) | `RunConfig(resources=lambda ctx: build_resources(settings, ctx))` | `Chat` закрывает factory-built ресурсы после хода |
| тесты | `FakeLLM`/`FakeEmbedder` в `RuntimeResources` | тест |

Для app-wide профиля соберите один раз и держите на процесс:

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

Для `Chat` используйте zero-arg factory (или factory с `ResourceContext`) как
`config.resources`; per-turn ресурсы закрываются после каждого хода.

## Справочник LLMSpec

- `provider` покрывает все chat-фабрики: `openai`, `openrouter`, `anthropic`,
  `gemini`, `azure`, `ollama`, `cerebras`, `deepseek`, `fireworks`,
  `github-models`, `groq`, `mistral`, `nvidia`, `perplexity`, `qwen`, `together`,
  `xai`, `zai`, плюс `openai-compatible`/`compatible`/`local`/`vllm`/`lmstudio`
  и `custom`. Алиасы: `claude`, `google`, `github`, `nvidia-nim`.
- Нативные дефолты остаются в фабрике: OpenRouter fast mode (`reasoning`
  выключен), Anthropic `x-api-key`/raw-key и 4096 токенов, Gemini
  `x-goog-api-key`, env-настройки вендорных OpenAI-compatible провайдеров,
  `ollama` без ключа. `auth_header`/`auth_scheme` задавайте только для
  override; `raw_key=True` отправляет ключ без схемы.
- `azure`: `base_url` — endpoint ресурса, `model` — deployment; `ollama`
  собирается без ключа; `openai-compatible` требует `base_url`.
- `api_key` не попадает в `repr`; `api_key_env` задаёт имя переменной. Явные
  `api_key`/`api_key_env` не откатываются молча на стандартную env-переменную
  провайдера.
- `allow_anonymous=True` — для локального endpoint без auth (Ollama, vLLM,
  LM Studio). Это явный флаг: отсутствие ключа — конфигурационный исход, а не
  молчаливый неаутентифицированный запуск.
- `extra_headers`/`extra_body`/`stream_usage` передаются только провайдерам,
  которые их принимают (нативные Anthropic/Gemini отличаются); остальные поля
  общие.
- `from_mapping(mapping, prefix=...)` принимает имена полей dataclass,
  `timeout_seconds` как alias для `timeout` и `SecretStr`-значения.
  `from_env(prefix="REACTIFACT_LLM_")` читает те же ключи из окружения.

## Эмбеддинги

`EmbeddingSpec` — тот же settings-контракт для `/embeddings`: `openai`,
`mistral`, `openrouter`, `together`, `fireworks`, `qwen`, `nvidia` и
кастомный OpenAI-compatible endpoint (`custom` / `openai-compatible`).

```python
from reactifact.providers import EmbeddingSpec

embedder = EmbeddingSpec.from_mapping(
    settings.model_dump(), prefix="embedding_"
).build_required()
resources = RuntimeResources(llm=llm, embedder=embedder)
```

Форма та же, что у `LLMSpec`: опциональный `provider` выводится из base URL,
`api_key`/`api_key_env` (SecretStr поддерживается), `proxy`, `timeout`,
`retry_attempts`, `retry_backoff`, `min_interval`, auth-override и
`allow_anonymous` для локального endpoint. `build()` возвращает `None` +
`on_error`; `build_required()` бросает `ProviderConfigError`; `describe()`
добавляет `configured`, `has_api_key`, timeout, `retry_attempts`,
`retry_backoff` и `min_interval` и не содержит секретов. Пустой профиль
`embedding_*` оставляет `embedder=None` для лексического fallback.

## Чат-провайдеры

### Pacing и retry backoff

Лимиты — свойство провайдера, а не слоя, который нарезает батчи. `min_interval`
разносит **старты** вызовов и оборачивает собранный провайдер в
`PacedLLM`/`PacedEmbedder`:

```python
from reactifact.providers import PacedEmbedder

embedder = PacedEmbedder(inner, min_interval=1.0)
# или через spec: EmbeddingSpec(..., min_interval=1.0).build()
```

`0` (по умолчанию) — настоящий passthrough. Конкурентные вызовы разрешены,
разносятся только их старты. Один OpenAI-compatible `embed()` — один HTTP
запрос, поэтому это и есть интервал между запросами. Ретраи сохраняют свой
backoff: `retry_backoff` (по умолчанию `0.5` с) — базовая задержка
экспоненциального расписания `retry_attempts`.

`OpenAICompatProvider` — универсальный клиент, совместимый с OpenAI, он же основа
вендорных фабрик. Поддерживает:

- `api_base` / кастомный `proxy` (базовый URL) и `auth_scheme`/`auth_header`.
- `_network_knobs` — proxy/auth-заголовок/auth-схема из
  `<PREFIX>_PROXY`/`<PREFIX>_AUTH_HEADER`/`<PREFIX>_AUTH_SCHEME` или явных
  overrides.
- `retry_attempts` (по умолчанию `3`) — 408/429 и все 5xx плюс сетевые ошибки
  (обрыв соединения, таймаут) повторяются с джиттерным экспоненциальным
  backoff; не-retryable 4xx никогда не повторяются. `retry_backoff` (по
  умолчанию `0.5` с) — базовая задержка; `Retry-After` (секунды или HTTP-date)
  перекрывает её для этого повтора (ограничен 60 с). Работает для
  `complete()`, медиа-вызовов и для `stream()` только до отдачи первого
  чанка — после этого перезапуск продублировал бы уже полученный текст,
  поэтому ошибка пробрасывается; см. [Надёжность](#reliability) ниже.
- `stream` для посимвольных `LLMResponseChunk`. Терминальные чанки несут
  `finish_reason` и `usage`, когда провайдер его сообщает.
- `LLMRequest.headers` подмешиваются в HTTP-заголовки конкретного вызова
  (перекрывая дефолты провайдера) у `OpenAICompatProvider`,
  `AnthropicProvider` и `GeminiProvider`; `LLMRequest.extra` пробрасывает
  провайдер-специфичные поля payload (`model` остаётся override'ом модели).
- Native tool-calling (`native_complete`, `ToolLoop`,
  `ToolUse(mode="native")`) работает с OpenAI-совместимым
  `tools`/`tool_calls`, блоками Anthropic `tool_use`/`tool_result` и частями
  Gemini `functionCall`/`functionResponse` (включая streaming-дельты), плюс
  текстовый DSML/Hermes fallback.
- Reasoning/thinking не смешивается с ответом: блоки `thinking` Anthropic,
  части `thought` Gemini и `reasoning_content`/`reasoning` у
  OpenAI-совместимых провайдеров заполняют `LLMResponse.reasoning` (и
  `LLMResponseChunk.reasoning` в streaming). `RecordingLLM` записывает его в
  `LLMCall.reasoning`, `MaskingLLM` восстанавливает в нём плейсхолдеры, а
  `ToolLoop(stream=True)` эмитит события `ReasoningDelta`. Usage и
  `finish_reason`/`stop_reason` провайдера сохраняются единообразно, включая
  терминальные streaming-чанки.
- Structured output мапит `response_format` в нативную схему провайдера:
  Anthropic добавляет вынужденный инструмент `tool_use` с JSON Schema и
  парсит его input JSON; Gemini ставит `response_mime_type:
  application/json` и `responseSchema`; OpenAI-совместимые пробрасывают
  `response_format`. Поэтому `structured_llm`/`json_schema_llm` работают не
  только с OpenAI, но и с Anthropic и Gemini.

11 из вендорных `*_llm` фабрик ниже (Cerebras, DeepSeek, Fireworks, GitHub
Models, Groq, NVIDIA NIM, Perplexity, Qwen, Together, xAI, z.ai) собраны из
одной фабрики-конструктора `_openai_compat_llm(env_prefix=...,
default_model=..., default_base_url=...)` — каждый вендорный модуль это
3-строчный конфиг, а не отдельно скопированная функция.

| Фабрика | Вендор |
| --- | --- |
| `openai_llm` / `openai_embedder` | OpenAI |
| `anthropic_llm` | Anthropic |
| `mistral_llm` / `mistral_embedder` | Mistral |
| `deepseek_llm` | DeepSeek |
| `openrouter_llm` / `openrouter_embedder` / `openrouter_speech` | OpenRouter (много вендоров: чат, изображения, видео, эмбеддинги, TTS — не STT, см. ниже) |
| `groq_llm` / `groq_transcriber` | Groq (быстрый инференс; Whisper STT) |
| `xai_llm` | xAI (`grok`) |
| `together_llm` / `together_embedder` | Together AI |
| `fireworks_llm` / `fireworks_embedder` | Fireworks |
| `azure_llm` | Azure OpenAI |
| `cerebras_llm` | Cerebras (быстрый инференс) |
| `github_models_llm` | GitHub Models |
| `qwen_llm` / `qwen_embedder` | Qwen/百炼 (DashScope) |
| `nvidia_nim_llm` / `nvidia_embedder` | NVIDIA NIM |
| `perplexity_llm` | Perplexity |
| `zai_llm` | Z.ai |
| `ollama_llm` | локальный Ollama |
| `gemini_llm` | Google Gemini (`GeminiProvider`) |

Каждая фабрика embedder/speech/transcriber выше проверена по документации
самого вендора, а не предположена из «раз чат OpenAI-совместим, то и
остальное тоже» — некоторые возможности, которые выглядят так, будто должны
существовать в OpenAI-совместимом виде, на деле нет. Конкретный пример:
`/audio/transcriptions` (STT) у OpenRouter принимает JSON с base64, а не
multipart-загрузку файла, которую ожидает `OpenAICompatTranscriber` (и любой
другой транскрайбер здесь) — реальное различие API, поэтому
`openrouter_transcriber` намеренно нет.

## Изображения, речь, видео

| Способность | Провайдеры |
| --- | --- |
| Изображения | `OpenAICompatImageProvider` (любой image API), `OpenRouterImageProvider`, `GeminiImageProvider`, `gemini_image`, `image_from_env` |
| Эмбеддинги | `OpenAICompatEmbedder`, `openai_embedder`, `mistral_embedder`, `openrouter_embedder`, `together_embedder`, `fireworks_embedder`, `qwen_embedder`, `nvidia_embedder`, `embedder_from_env` |
| Речь (TTS) | `OpenAICompatSpeech`, `openrouter_speech`, `speech_from_env` |
| Речь (STT) | `OpenAICompatTranscriber`, `groq_transcriber`, `transcriber_from_env` |
| Видео | `SoraVideoProvider`, `RunwayVideoProvider`, `LumaVideoProvider`, `OpenRouterVideoProvider`, `video_from_env` — `generate()`/`fetch()`/`download()` все с ретраями (та же политика, что у чата); сам `poll()` терпит `fetch()`, упавший даже после своего ретрая, и продолжает опрос до `timeout`, а не бросает многоминутную задачу из-за одного сетевого сбоя |

Каждая `*_from_env` принимает `**overrides`, чтобы в тестах можно было внедрить
конфигурацию без переменных окружения.

## .env-справочник (примеры)

В каждом демо есть `.env.example`; типичный набор для чат-модели:

```dotenv
# выбор модели (его читают фабрики *_from_env)
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=sk-...
OPENROUTER_MODEL=deepseek/deepseek-chat

# опционально
EMBEDDING_PROVIDER=mistral
MISTRAL_API_KEY=...
IMAGE_PROVIDER=openrouter
IMAGE_MODEL=google/gemini-2.0-flash-exp:free
```

## Надёжность {: #reliability }

**Ретраи.** У каждого провайдера (`OpenAICompatProvider`/`Embedder`,
`AnthropicProvider`, `GeminiProvider`, `OpenAICompatImageProvider`,
`OpenAICompatSpeech`/`Transcriber`, все четыре видео-провайдера) есть
`retry_attempts` (по умолчанию `3`) — 408, 429 и все 5xx плюс сетевые ошибки
повторяются с джиттерным экспоненциальным backoff через
`reactifact.providers._retry.with_retry`; числовой или HTTP-date
`Retry-After` перекрывает задержку этого повтора (ограничен 60 с).
Не-retryable 4xx (auth/bad request) никогда не повторяются, потому что повтор
неправильной настройки только откладывает реальную ошибку. `retry_attempts=1`
отключает ретраи. Для стриминга используется `with_stream_retry`: транзиентные
сбои до первого чанка повторяются, а после отданного чанка ошибка
пробрасывается.

**Failover.** `RouterLLM([primary, secondary, …])` вызывает провайдеров по
порядку и переходит к следующему при сбое — недоступность провайдера, лимит
запросов или отсутствующий ключ, пока другой работает. По умолчанию падение
любого исключения запускает fallback; `should_fallback=` сужает это (напр.
`retryable_only` пропускает 4xx, который повторится у всех). `stream()` тоже
переходит к следующему провайдеру, если падение случилось до первого чанка;
после отданного чанка ошибка пробрасывается (переиграть уже полученный префикс
нельзя). Колбэк `on_fallback(provider, exc)` вызывается перед переходом.

**Точный кэш.** `CachingLLM(provider)` ключует каждый `complete()` по всему
запросу (model, messages, temperature, …) и отвечает на повтор без вызова
провайдера — без токенов и задержки; `cache=KVCache(FileKVBackend(…))` делает
его переживающим рестарт. Хит помечается (`raw={"reactifact_cache": "hit"}`), и
`BudgetLLM` его **не** списывает. Сознательно не семантический (приближённое
совпадение ответило бы на другой вопрос), `stream()` не кэшируется.

```python
from reactifact.cache import CachingLLM, KVCache
from reactifact.checkpoints import SQLiteKVBackend
from reactifact.routing import RouterLLM, retryable_only

resources.llm = CachingLLM(                     # кэш снаружи
    RouterLLM([openrouter_llm(), groq_llm()],   # failover в середине
              should_fallback=retryable_only),
    cache=KVCache(SQLiteKVBackend("llm-cache.db")),
)
```

**Маскирование промпта.** `reactifact.masking.MaskingLLM` оборачивает провайдера
и отправляет типизированные плейсхолдеры (`[[EMAIL:…]]`) вместо PII или
словарных терминов, а в ответе восстанавливает их; см.
[Trust & safety](safety.md). Ставьте обёртку **снаружи**
кэша, чтобы ключ кэша содержал плейсхолдеры, а не оригиналы.

**Жизненный цикл HTTP-клиента.** Каждый провайдер лениво открывает
`httpx.AsyncClient` и владеет им — рантайм ничего не закрывает сам. Вызывайте
`await resources.aclose()` (`RuntimeResources`) сами при реальном завершении
работы (FastAPI `lifespan` или конец скрипта):

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await resources.aclose()

app = FastAPI(lifespan=lifespan)
```

Единственное исключение — **callable** `RunConfig.resources`
(например, `resources=lambda ctx: build_resources(ctx)`): свежий
`RuntimeResources` — и, как правило, свежий провайдер + HTTP-клиент —
собирается на каждый ход, поэтому `Chat` сам закрывает его после хода: больше
никто на этот инстанс не сошлётся. Обычный (не-callable)
`RunConfig.resources` не трогается — он должен пережить ход.

## Температура и max_tokens — дефолты провайдера, переопределение на вызове

`temperature` и `max_tokens` — это **дефолты уровня провайдера**, которые можно
переопределить на каждом вызове. `None` на обоих уровнях означает, что поле не
отправляется в запрос и API применит свой дефолт.

```python
from reactifact.providers import openai_llm

# дефолт провайдера для всех запросов через него
llm = openai_llm(model="gpt-4o-mini", temperature=0.7, max_tokens=2048)
```

Переопределение на вызове побеждает (например, детерминированный экстрактор,
который не должен «блуждать»):

```python
body = await structured_llm(llm, schema=AnswerBody, user=text, temperature=0.0)
```

Порядок разрешения: **вызов → провайдер → поле не отправляется**. То же
касается `llm_reply`, `create_tool_agent`, tool loops (атрибуты класса
`temperature`/`max_tokens`, `None` = дефолт провайдера) и image-провайдера
(дефолты `n`/`size`/`quality` в конструкторе, переопределение на вызове через
`generate(prompt, size=...)`). Anthropic всегда отправляет `max_tokens` (этого
требует API) — по умолчанию `4096`, меняется в конструкторе.

## Детерминированный демо-режим

Когда LLM не настроен (`llm_from_env()` возвращает `None` и фолбэк не задан),
демо переходят на детерминированное поведение: заготовленные варианты, фолбэк-
планы, правило-суммирование. Правило строгое: настроенная модель, *вернувшая
ничего полезного*, сообщается честно (никогда не подменяется заглушками
молча); детерминированный фолбэк — только для режима «модели нет вовсе».