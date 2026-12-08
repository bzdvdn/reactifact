"""Declarative embedding-provider specs: one value -> one embedder or `None`.

`EmbeddingSpec` is the embedding counterpart of `LLMSpec`. The supported
providers all expose an OpenAI-compatible `/embeddings` endpoint; a custom
endpoint uses the generic compatible client.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any, Literal, cast

from pydantic import SecretStr

from .contracts import EmbeddingProvider
from .pacing import PacedEmbedder
from .spec import ErrorHandler, ProviderConfigError, ProviderDescription

_ProviderStyle = Literal["factory", "compatible"]

_EMBEDDER_PROVIDERS: dict[str, tuple[str, str]] = {
    "openai": ("openai", "openai_embedder"),
    "mistral": ("mistral", "mistral_embedder"),
    "openrouter": ("openrouter", "openrouter_embedder"),
    "together": ("together", "together_embedder"),
    "fireworks": ("fireworks", "fireworks_embedder"),
    "qwen": ("qwen", "qwen_embedder"),
    "nvidia": ("nvidia", "nvidia_embedder"),
}

_PROVIDER_ALIASES = {
    "compatible": "openai-compatible",
    "custom": "openai-compatible",
    "local": "openai-compatible",
    "vllm": "openai-compatible",
    "lmstudio": "openai-compatible",
    "openai_compatible": "openai-compatible",
}

_COMPATIBLE_NAMES = {"openai-compatible"}


@dataclass(frozen=True, slots=True)
class EmbeddingSpec:
    """A settings-shaped embedding provider.

    `provider` is optional: OpenRouter is inferred from the base URL, otherwise
    the OpenAI-compatible client is used. A custom endpoint is selected with
    `provider="custom"` (or `"openai-compatible"`), which requires `base_url`.
    """

    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = field(default=None, repr=False)
    api_key_env: str | None = None
    proxy: str | None = None
    timeout: float = 60.0
    retry_attempts: int = 3
    #: Base delay in seconds for a transient retry (exponential from there).
    retry_backoff: float = 0.5
    #: Minimum spacing between embedding call starts; 0 disables pacing.
    min_interval: float = 0.0
    auth_header: str | None = None
    auth_scheme: str | None = None
    #: Send the key raw (no scheme) with the provider's header.
    raw_key: bool = False
    #: A local/self-hosted endpoint that accepts requests without a key.
    allow_anonymous: bool = False

    def __post_init__(self) -> None:
        if self.provider is not None and not self.provider.strip():
            raise ValueError(
                "EmbeddingSpec.provider must be a non-empty string or None"
            )
        if self.timeout <= 0:
            raise ValueError("EmbeddingSpec.timeout must be > 0")
        if self.retry_attempts < 1:
            raise ValueError("EmbeddingSpec.retry_attempts must be >= 1")
        if self.retry_backoff < 0:
            raise ValueError("EmbeddingSpec.retry_backoff must be >= 0")
        if self.min_interval < 0:
            raise ValueError("EmbeddingSpec.min_interval must be >= 0")
        if self.api_key_env is not None and not self.api_key_env.strip():
            raise ValueError("EmbeddingSpec.api_key_env must be a non-empty string")

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, Any],
        *,
        prefix: str = "",
    ) -> EmbeddingSpec | None:
        """Build a spec from a settings mapping, optionally prefixed.

        `model_name`, `api_token` and `api_token_env` are aliases for `model`,
        `api_key` and `api_key_env` (the canonical key wins).
        """
        normalized = {str(key).lower(): value for key, value in dict(values).items()}

        def get(name: str) -> Any:
            key = f"{prefix}{name}".lower() if prefix else name.lower()
            return normalized.get(key)

        def string(name: str) -> str | None:
            value = get(name)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value is None:
                return None
            text = str(value).strip()
            return text or None

        provider = string("provider")
        model = string("model") or string("model_name")
        base_url = string("base_url")
        api_key = string("api_key") or string("api_token")
        api_key_env = string("api_key_env") or string("api_token_env")
        if not any((provider, model, base_url)):
            return None

        kwargs: dict[str, Any] = {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
            "api_key_env": api_key_env,
            "proxy": string("proxy"),
            "auth_header": string("auth_header"),
            "auth_scheme": string("auth_scheme"),
        }
        for name in (
            "timeout",
            "retry_attempts",
            "retry_backoff",
            "min_interval",
            "raw_key",
            "allow_anonymous",
        ):
            value = get(name)
            if value is not None:
                kwargs[name] = value
        timeout_seconds = get("timeout_seconds")
        if timeout_seconds is not None and "timeout" not in kwargs:
            kwargs["timeout"] = timeout_seconds
        return cls(**kwargs)

    @classmethod
    def from_env(
        cls,
        *,
        prefix: str = "REACTIFACT_EMBEDDING_",
    ) -> EmbeddingSpec | None:
        """Read a spec from environment variables."""
        return cls.from_mapping(os.environ, prefix=prefix)

    def build(
        self,
        *,
        on_error: ErrorHandler | None = None,
    ) -> EmbeddingProvider | None:
        """Construct the embedder, or return `None` and report why.

        A positive `min_interval` wraps the result in `PacedEmbedder`.
        """
        provider = self._build_unpaced(on_error=on_error)
        if provider is None or self.min_interval <= 0:
            return provider
        return PacedEmbedder(provider, min_interval=self.min_interval)

    def _build_unpaced(
        self,
        *,
        on_error: ErrorHandler | None = None,
    ) -> EmbeddingProvider | None:
        name = self._provider_name()
        try:
            if name in _COMPATIBLE_NAMES:
                return self._build_compatible(on_error)
            provider = _EMBEDDER_PROVIDERS.get(name)
            if provider is None:
                self._report(on_error, "unknown_provider", None)
                return None
            return self._build_factory(provider, on_error)
        except Exception as exc:  # noqa: BLE001 — availability is an outcome
            self._report(on_error, "build_error", exc)
            return None

    def build_required(
        self,
        *,
        on_error: ErrorHandler | None = None,
    ) -> EmbeddingProvider:
        """Like `build()`, but raise `ProviderConfigError` instead of `None`."""
        error: list[tuple[str, BaseException | None]] = []

        def report(reason: str, exc: BaseException | None) -> None:
            error.append((reason, exc))
            if on_error is not None:
                on_error(reason, exc)

        provider = self.build(on_error=report)
        if provider is not None:
            return provider
        reason, exc = error[0] if error else ("unknown_provider", None)
        raise ProviderConfigError(reason, self, exc)

    def describe(self) -> ProviderDescription:
        """A credential-free description for doctor/logs."""
        return {
            "provider": self._provider_name(),
            "model": self.model,
            "base_url": self.base_url,
            "configured": self.is_configured,
            "has_api_key": self._key() is not None,
            "api_key_env": self.api_key_env,
            "allow_anonymous": self.allow_anonymous,
            "timeout": self.timeout,
            "retry_attempts": self.retry_attempts,
            "retry_backoff": self.retry_backoff,
            "min_interval": self.min_interval,
        }

    @property
    def is_configured(self) -> bool:
        """Whether a profile (not merely a key) was supplied."""
        return bool(self.provider or self.model or self.base_url)

    def _provider_name(self) -> str:
        name = (self.provider or "").strip().lower().replace("_", "-")
        if name:
            return _PROVIDER_ALIASES.get(name, name)
        host = (self.base_url or "").lower()
        if "openrouter.ai" in host:
            return "openrouter"
        return "openai"

    def _build_factory(
        self,
        provider: tuple[str, str],
        on_error: ErrorHandler | None,
    ) -> EmbeddingProvider | None:
        if self._has_explicit_key and self._key() is None:
            self._report(on_error, "missing_key", None)
            return None
        module_name, factory_name = provider
        module = import_module(f".{module_name}", __package__)
        factory: Callable[..., Any] = getattr(module, factory_name)
        kwargs = self._kwargs()
        if self.model is not None:
            kwargs["model"] = self.model
        if self.base_url is not None:
            kwargs["base_url"] = self.base_url
        built = factory(api_key=self._key(), **kwargs)
        return self._validate(built, on_error)

    def _build_compatible(
        self,
        on_error: ErrorHandler | None,
    ) -> EmbeddingProvider | None:
        if not self.base_url:
            self._report(on_error, "missing_base_url", None)
            return None
        if self._has_explicit_key and self._key() is None:
            self._report(on_error, "missing_key", None)
            return None
        from .openai import openai_embedder

        kwargs = self._kwargs()
        if self.model is not None:
            kwargs["model"] = self.model
        built = openai_embedder(
            base_url=self.base_url,
            api_key=self._key(),
            **kwargs,
        )
        return self._validate(built, on_error)

    def _validate(
        self,
        built: Any,
        on_error: ErrorHandler | None,
    ) -> EmbeddingProvider | None:
        if built is None:
            self._report(on_error, "missing_key", None)
            return None
        if not self.allow_anonymous and getattr(built, "api_key", None) is None:
            self._report(on_error, "missing_key", None)
            return None
        return cast(EmbeddingProvider, built)

    def _kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "proxy": self.proxy,
            "timeout": self.timeout,
            "retry_attempts": self.retry_attempts,
            "retry_backoff": self.retry_backoff,
        }
        if self.auth_header is not None:
            kwargs["auth_header"] = self.auth_header
        if self.raw_key:
            kwargs["auth_scheme"] = None
        elif self.auth_scheme is not None:
            kwargs["auth_scheme"] = self.auth_scheme
        return kwargs

    @property
    def _has_explicit_key(self) -> bool:
        return self.api_key is not None or bool(self.api_key_env)

    def _key(self) -> str | None:
        if self.api_key is not None:
            return self.api_key or None
        if self.api_key_env:
            return os.getenv(self.api_key_env) or None
        return None

    @staticmethod
    def _report(
        on_error: ErrorHandler | None, reason: str, exc: BaseException | None
    ) -> None:
        if on_error is not None:
            on_error(reason, exc)


__all__ = ["EmbeddingSpec"]
