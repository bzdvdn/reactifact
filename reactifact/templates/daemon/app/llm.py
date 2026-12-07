"""Provider construction from the daemon's LLM profile.

`LLMSpec.from_mapping` turns the `llm_*` settings into the canonical provider
spec: one profile, one provider, with OpenRouter/Ollama inferred from the base
URL. An empty profile keeps the loop offline instead of guessing a vendor.
"""

from __future__ import annotations

from reactifact.providers import LLMProvider, LLMSpec

from app.config import Settings


def build_llm(settings: Settings) -> LLMProvider | None:
    """Build the chat provider; `None` when the LLM profile is not configured."""
    spec = LLMSpec.from_mapping(settings.model_dump(), prefix="llm_")
    return spec.build() if spec is not None else None


__all__ = ["build_llm"]
