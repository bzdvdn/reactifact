"""Provider construction from the app's LLM profile.

One profile, one provider: `APP_LLM_PROVIDER` is optional (inferred from the
base URL), and an unconfigured profile means the app runs offline instead of
guessing a vendor. The factories below are reactifact's public provider
constructors, so vendor-specific auth and defaults stay in the library.
"""

from __future__ import annotations

from typing import Any

from pydantic import SecretStr
from reactifact.providers import LLMProvider
from reactifact.providers.ollama import ollama_llm
from reactifact.providers.openai import openai_llm
from reactifact.providers.openrouter import openrouter_llm

from app.config import Settings


def _secret(value: SecretStr | None) -> str | None:
    if value is None:
        return None
    return value.get_secret_value() or None


def _resolve_provider(settings: Settings) -> str:
    """Use the explicit provider label, or infer it from the endpoint."""
    name = settings.llm_provider.strip().lower()
    if name in {"custom", "openai_compatible"}:
        return "openai"
    if name:
        return name
    host = settings.llm_base_url.lower()
    if "openrouter.ai" in host:
        return "openrouter"
    if "11434" in host or "ollama" in host:
        return "ollama"
    return "openai"


def build_llm(settings: Settings) -> LLMProvider | None:
    """Build the chat provider; `None` when the LLM profile is not configured."""
    if not settings.llm_configured:
        return None

    provider = _resolve_provider(settings)
    kwargs: dict[str, Any] = {
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "timeout": settings.llm_timeout_seconds,
        "proxy": settings.llm_proxy or None,
        "retry_attempts": settings.llm_retry_attempts,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
    }
    if provider == "openrouter":
        return openrouter_llm(api_key=_secret(settings.llm_api_key), **kwargs)
    if provider == "ollama":
        return ollama_llm(**kwargs)
    return openai_llm(api_key=_secret(settings.llm_api_key), **kwargs)


__all__ = ["build_llm"]
