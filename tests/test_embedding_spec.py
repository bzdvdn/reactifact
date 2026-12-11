"""`EmbeddingSpec`: the settings-shaped embedder profile."""

from __future__ import annotations

import pytest
from pydantic import SecretStr
from reactifact.providers import (
    EmbeddingSpec,
    OpenAICompatEmbedder,
    ProviderConfigError,
)


def _reasons() -> tuple[list[str], object]:
    reasons: list[str] = []

    def on_error(reason: str, _exc: BaseException | None) -> None:
        reasons.append(reason)

    return reasons, on_error


def test_openai_embedder_uses_its_defaults():
    provider = EmbeddingSpec(provider="openai", api_key="sk-test").build()
    assert isinstance(provider, OpenAICompatEmbedder)
    assert provider.model == "text-embedding-3-small"
    assert provider.base_url == "https://api.openai.com/v1"
    assert provider.api_key == "sk-test"


def test_provider_is_inferred_from_the_base_url():
    provider = EmbeddingSpec(
        base_url="https://openrouter.ai/api/v1",
        model="openai/text-embedding-3-small",
        api_key="sk-or",
    ).build()
    assert isinstance(provider, OpenAICompatEmbedder)
    assert provider.base_url == "https://openrouter.ai/api/v1"
    assert provider.model == "openai/text-embedding-3-small"


def test_custom_endpoint_can_be_anonymous():
    provider = EmbeddingSpec(
        provider="custom",
        base_url="http://localhost:11434/v1",
        model="nomic-embed-text",
        allow_anonymous=True,
    ).build()
    assert isinstance(provider, OpenAICompatEmbedder)
    assert provider.api_key is None
    assert provider.model == "nomic-embed-text"


def test_custom_endpoint_requires_a_base_url():
    reasons, on_error = _reasons()
    assert (
        EmbeddingSpec(provider="custom", api_key="sk").build(on_error=on_error) is None
    )
    assert reasons == ["missing_base_url"]


def test_embedder_signature_distinguishes_endpoints():
    first = EmbeddingSpec(
        base_url="https://a.example/v1",
        model="nomic-embed-text",
        allow_anonymous=True,
    ).build()
    second = EmbeddingSpec(
        base_url="https://b.example/v1",
        model="nomic-embed-text",
        allow_anonymous=True,
    ).build()
    same = EmbeddingSpec(
        base_url="https://a.example/v1",
        model="nomic-embed-text",
        allow_anonymous=True,
    ).build()

    assert isinstance(first, OpenAICompatEmbedder)
    assert isinstance(second, OpenAICompatEmbedder)
    assert isinstance(same, OpenAICompatEmbedder)
    assert first.signature == same.signature
    assert first.signature != second.signature


def test_missing_key_is_reported_and_required_raises(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    reasons, on_error = _reasons()
    assert EmbeddingSpec(provider="openai").build(on_error=on_error) is None
    assert reasons == ["missing_key"]

    with pytest.raises(ProviderConfigError) as caught:
        EmbeddingSpec(provider="openai").build_required()
    assert caught.value.reason == "missing_key"


def test_unknown_provider_is_reported():
    reasons, on_error = _reasons()
    assert EmbeddingSpec(provider="nope").build(on_error=on_error) is None
    assert reasons == ["unknown_provider"]


def test_from_mapping_reads_prefixed_settings():
    spec = EmbeddingSpec.from_mapping(
        {
            "embedding_provider": "openrouter",
            "embedding_model": "openai/text-embedding-3-small",
            "embedding_api_key": SecretStr("sk-or"),
            "embedding_timeout_seconds": 7.5,
            "unrelated": "ignored",
        },
        prefix="embedding_",
    )
    assert spec is not None
    assert spec.provider == "openrouter"
    assert spec.timeout == 7.5
    provider = spec.build_required()
    assert isinstance(provider, OpenAICompatEmbedder)
    assert provider.api_key == "sk-or"


def test_from_mapping_returns_none_for_an_empty_profile():
    assert (
        EmbeddingSpec.from_mapping({"embedding_model": ""}, prefix="embedding_") is None
    )


def test_from_env_uses_the_requested_prefix(monkeypatch):
    monkeypatch.setenv("TEST_EMBEDDING_PROVIDER", "openai")
    monkeypatch.setenv("TEST_EMBEDDING_MODEL", "embed-test")
    monkeypatch.setenv("TEST_EMBEDDING_API_KEY", "sk-test")
    spec = EmbeddingSpec.from_env(prefix="TEST_EMBEDDING_")
    assert spec is not None
    assert spec.provider == "openai"
    assert spec.model == "embed-test"
    assert spec.build_required().api_key == "sk-test"


def test_describe_does_not_expose_the_api_key():
    described = EmbeddingSpec(
        provider="openai", model="embed-test", api_key="sk-secret"
    ).describe()
    assert described["has_api_key"] is True
    assert "sk-secret" not in repr(described)


def test_from_mapping_does_not_configure_from_a_key_alone():
    assert (
        EmbeddingSpec.from_mapping(
            {"embedding_api_key": "sk-only"}, prefix="embedding_"
        )
        is None
    )


def test_describe_exposes_operational_fields_without_the_key():
    described = EmbeddingSpec(
        provider="openai",
        model="embed-test",
        api_key="sk-secret",
        timeout=8.0,
        retry_attempts=2,
    ).describe()
    assert described["configured"] is True
    assert described["timeout"] == 8.0
    assert described["retry_attempts"] == 2
    assert "sk-secret" not in repr(described)


def test_from_mapping_accepts_settings_aliases():
    spec = EmbeddingSpec.from_mapping(
        {
            "provider": "custom",
            "base_url": "http://localhost/v1",
            "model_name": "embed-alias",
            "api_token": "sk-token",
            "api_token_env": "EMBED_TOKEN",
        }
    )
    assert spec is not None
    assert spec.model == "embed-alias"
    assert spec.api_key == "sk-token"
    assert spec.api_key_env == "EMBED_TOKEN"


def test_from_mapping_prefers_canonical_names_over_aliases():
    spec = EmbeddingSpec.from_mapping(
        {
            "provider": "custom",
            "base_url": "http://localhost/v1",
            "model": "canonical",
            "model_name": "alias",
            "api_key": "canonical-token",
            "api_token": "alias-token",
        }
    )
    assert spec is not None
    assert spec.model == "canonical"
    assert spec.api_key == "canonical-token"
