"""Provider-aware `TokenCounter` adapters for token-budget compaction.

`TokenCounter` itself lives in `reactifact.context_builder`; this module adds
concrete adapters that plug into `TokenBudgetContextBuilder`,
`add_token_budget_compactor`, `ChatMemory(token_counter=...)`,
`TokenBudgetHistoryCompactor` and `ObservationStoreCompactor`:

- `CachingTokenCounter` — memoizes any counter by sha256(text);
- `TiktokenTokenCounter` — local `tiktoken` encodings (optional dependency);
- `AnthropicTokenCounter` — Anthropic `/v1/messages/count_tokens`;
- `GeminiTokenCounter` — Gemini `models/{model}:countTokens`;
- `HttpTokenCounter` — custom HTTP count-tokens endpoint.

Endpoint adapters are synchronous (like `TokenCounter.count`), cache counts by
default (avoiding a network call per message per compaction pass) and fail
with `TokenCountError` unless an explicit `fallback=` counter is supplied.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any

from .context_builder import TokenCounter

ErrorCallback = Callable[[Exception], None]


class TokenCountError(RuntimeError):
    """A configured token-counting endpoint failed or returned invalid data."""


def _validate_cache_entries(cache_entries: int) -> int:
    if cache_entries < 0:
        raise ValueError("cache_entries must be >= 0")
    return cache_entries


class CachingTokenCounter:
    """Memoizing `TokenCounter` wrapper (LRU by sha256 of the input text)."""

    def __init__(self, inner: TokenCounter, *, max_entries: int = 4096) -> None:
        if max_entries < 1:
            raise ValueError("CachingTokenCounter: max_entries must be >= 1")
        self.inner = inner
        self.max_entries = max_entries
        self._cache: OrderedDict[str, int] = OrderedDict()
        self._lock = threading.Lock()

    def count(self, text: str) -> int:
        if not text:
            return 0
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        value = int(self.inner.count(text))
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
        return value

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)


class _TiktokenRaw:
    def __init__(self, owner: TiktokenTokenCounter) -> None:
        self._owner = owner

    def count(self, text: str) -> int:
        return self._owner._count_uncached(text)


class TiktokenTokenCounter:
    """Local token counting via `tiktoken` (optional dependency).

    Pass `encoding_name=` for a direct encoding (e.g. `"cl100k_base"`), or
    `model=` (default `"gpt-4o-mini"`) to resolve `encoding_for_model`. The
    encoder is created lazily on the first non-empty `count()`.
    """

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        *,
        encoding_name: str | None = None,
        cache_entries: int = 4096,
    ) -> None:
        self.model = model
        self.encoding_name = encoding_name
        self._encoder: Any | None = None
        self._cache_entries = _validate_cache_entries(cache_entries)
        self._cache = (
            CachingTokenCounter(_TiktokenRaw(self), max_entries=self._cache_entries)
            if self._cache_entries
            else None
        )

    def _load_encoder(self) -> Any:
        if self._encoder is not None:
            return self._encoder
        try:
            tiktoken = importlib.import_module("tiktoken")
        except ModuleNotFoundError:
            raise ImportError(
                "TiktokenTokenCounter requires the optional 'tiktoken' package. "
                "Install it with `pip install tiktoken`."
            ) from None
        if self.encoding_name:
            self._encoder = tiktoken.get_encoding(self.encoding_name)
        else:
            self._encoder = tiktoken.encoding_for_model(self.model)
        return self._encoder

    def _count_uncached(self, text: str) -> int:
        encoder = self._load_encoder()
        try:
            encoded = encoder.encode(text, disallowed_special=())
        except TypeError:  # pragma: no cover - minimal custom encoder/tiktoken stub
            encoded = encoder.encode(text)
        return len(list(encoded))

    def count(self, text: str) -> int:
        if not text:
            return 0
        if self._cache is None:
            return self._count_uncached(text)
        return self._cache.count(text)


class _EndpointTokenCounter:
    """Shared HTTP/caching/error-policy implementation for provider adapters."""

    def __init__(
        self,
        *,
        timeout: float = 10.0,
        transport: Any | None = None,
        headers: Mapping[str, str] | None = None,
        fallback: TokenCounter | None = None,
        on_error: ErrorCallback | None = None,
        cache_entries: int = 4096,
    ) -> None:
        self.timeout = float(timeout)
        self.transport = transport
        self.headers = dict(headers or {})
        self.fallback = fallback
        self.on_error = on_error
        entries = _validate_cache_entries(cache_entries)
        self._cache: OrderedDict[str, int] = OrderedDict()
        self.max_entries = entries
        self._lock = threading.Lock()

    def _request_spec(self, text: str) -> tuple[str, dict[str, str], Any]:
        raise NotImplementedError

    def _extract(self, payload: Any) -> int:
        raise NotImplementedError

    def _count_uncached(self, text: str) -> int:
        import httpx

        url, headers, body = self._request_spec(text)
        try:
            with httpx.Client(
                timeout=self.timeout,
                transport=self.transport,
            ) as client:
                response = client.post(url, json=body, headers=headers)
            if response.status_code != 200:
                raise TokenCountError(
                    f"token-count endpoint returned HTTP {response.status_code}"
                )
            payload = response.json()
            value = self._extract(payload)
        except TokenCountError:
            raise
        except Exception as exc:  # noqa: BLE001 — normalized at this boundary
            raise TokenCountError(
                f"token-count endpoint failed: {type(exc).__name__}: {exc}"
            ) from exc
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TokenCountError(
                f"token-count endpoint returned invalid token count: {value!r}"
            )
        return value

    def count(self, text: str) -> int:
        if not text:
            return 0
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if self.max_entries:
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    return cached
        try:
            value = self._count_uncached(text)
        except TokenCountError as exc:
            if self.on_error is not None:
                self.on_error(exc)
            if self.fallback is None:
                raise
            return int(self.fallback.count(text))
        if self.max_entries:
            with self._lock:
                self._cache[key] = value
                self._cache.move_to_end(key)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
        return value

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()


class AnthropicTokenCounter(_EndpointTokenCounter):
    """Anthropic Messages `count_tokens` endpoint adapter.

    Sends `POST {base_url}/v1/messages/count_tokens` with `model` and the text
    as one user message; reads `input_tokens`.
    """

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        api_key_env: str = "ANTHROPIC_API_KEY",
        base_url: str = "https://api.anthropic.com",
        anthropic_version: str = "2023-06-01",
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        transport: Any | None = None,
        fallback: TokenCounter | None = None,
        on_error: ErrorCallback | None = None,
        cache_entries: int = 4096,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get(api_key_env)
        if not resolved_key:
            raise ValueError(
                "AnthropicTokenCounter requires api_key or "
                f"environment variable {api_key_env!r}"
            )
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = resolved_key
        self._anthropic_version = anthropic_version
        super().__init__(
            timeout=timeout,
            transport=transport,
            headers=headers,
            fallback=fallback,
            on_error=on_error,
            cache_entries=cache_entries,
        )

    def _request_spec(self, text: str) -> tuple[str, dict[str, str], Any]:
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": self._anthropic_version,
            "content-type": "application/json",
            **self.headers,
        }
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": text}],
        }
        return f"{self.base_url}/v1/messages/count_tokens", headers, body

    def _extract(self, payload: Any) -> int:
        if not isinstance(payload, dict) or "input_tokens" not in payload:
            raise TokenCountError(
                "Anthropic token-count response has no input_tokens field"
            )
        return int(payload["input_tokens"])


class GeminiTokenCounter(_EndpointTokenCounter):
    """Google Gemini `models/{model}:countTokens` endpoint adapter."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        api_key_env: str = "GEMINI_API_KEY",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        transport: Any | None = None,
        fallback: TokenCounter | None = None,
        on_error: ErrorCallback | None = None,
        cache_entries: int = 4096,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get(api_key_env)
        if not resolved_key:
            raise ValueError(
                "GeminiTokenCounter requires api_key or "
                f"environment variable {api_key_env!r}"
            )
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._api_key = resolved_key
        super().__init__(
            timeout=timeout,
            transport=transport,
            headers=headers,
            fallback=fallback,
            on_error=on_error,
            cache_entries=cache_entries,
        )

    def _request_spec(self, text: str) -> tuple[str, dict[str, str], Any]:
        headers = {
            "x-goog-api-key": self._api_key,
            "content-type": "application/json",
            **self.headers,
        }
        body = {"contents": [{"parts": [{"text": text}]}]}
        url = f"{self.base_url}/models/{self.model}:countTokens"
        return url, headers, body

    def _extract(self, payload: Any) -> int:
        if not isinstance(payload, dict) or "totalTokens" not in payload:
            raise TokenCountError(
                "Gemini token-count response has no totalTokens field"
            )
        return int(payload["totalTokens"])


def _default_response_extractor(payload: Any) -> int:
    if not isinstance(payload, dict):
        raise TokenCountError("token-count response must be a JSON object")
    for key in ("tokens", "input_tokens", "total_tokens", "totalTokens"):
        if key in payload:
            return int(payload[key])
    raise TokenCountError("token-count response has no token count field")


class HttpTokenCounter(_EndpointTokenCounter):
    """Generic POST token-count endpoint adapter.

    `request_builder(text)` builds the JSON body (default `{"text": text}`);
    `response_extractor(payload)` returns the integer count (default reads
    `tokens`/`input_tokens`/`total_tokens`/`totalTokens`).
    """

    def __init__(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 10.0,
        transport: Any | None = None,
        request_builder: Callable[[str], Any] | None = None,
        response_extractor: Callable[[Any], int] | None = None,
        fallback: TokenCounter | None = None,
        on_error: ErrorCallback | None = None,
        cache_entries: int = 4096,
    ) -> None:
        if not url:
            raise ValueError("HttpTokenCounter requires a non-empty url")
        self.url = url
        self._request_builder = request_builder or (lambda text: {"text": text})
        self._response_extractor = response_extractor or _default_response_extractor
        super().__init__(
            timeout=timeout,
            transport=transport,
            headers=headers,
            fallback=fallback,
            on_error=on_error,
            cache_entries=cache_entries,
        )

    def _request_spec(self, text: str) -> tuple[str, dict[str, str], Any]:
        headers = {"content-type": "application/json", **self.headers}
        return self.url, headers, self._request_builder(text)

    def _extract(self, payload: Any) -> int:
        try:
            return int(self._response_extractor(payload))
        except TokenCountError:
            raise
        except Exception as exc:  # noqa: BLE001 — malformed external payload
            raise TokenCountError(
                f"invalid token-count response: {type(exc).__name__}: {exc}"
            ) from exc


__all__ = [
    "AnthropicTokenCounter",
    "CachingTokenCounter",
    "GeminiTokenCounter",
    "HttpTokenCounter",
    "TiktokenTokenCounter",
    "TokenCountError",
]
