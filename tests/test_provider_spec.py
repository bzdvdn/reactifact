"""`LLMSpec`: declarative provider construction with honest fallbacks."""

from __future__ import annotations

import pytest
from reactifact.providers import LLMSpec, OpenAICompatProvider


def _reasons() -> tuple[list[str], object]:
    reasons: list[str] = []

    def on_error(reason: str, _exc: BaseException | None) -> None:
        reasons.append(reason)

    return reasons, on_error


def test_openai_without_key_returns_none_and_reports(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    reasons, on_error = _reasons()
    assert LLMSpec(provider="openai").build(on_error=on_error) is None
    assert reasons == ["missing_key"]


def test_explicit_key_builds_openai_provider():
    provider = LLMSpec(provider="openai", api_key="sk-test").build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.api_key == "sk-test"
    assert provider.model == "gpt-4o-mini"


def test_api_key_env_is_resolved(monkeypatch):
    monkeypatch.setenv("TEST_LLM_KEY", "sk-env")
    provider = LLMSpec(
        provider="openai",
        api_key_env="TEST_LLM_KEY",
    ).build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.api_key == "sk-env"


def test_missing_explicit_env_key_does_not_fall_back_to_openai_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-use")
    monkeypatch.delenv("MISSING_LLM_KEY", raising=False)
    reasons, on_error = _reasons()
    assert (
        LLMSpec(provider="openai", api_key_env="MISSING_LLM_KEY").build(
            on_error=on_error
        )
        is None
    )
    assert reasons == ["missing_key"]


def test_anonymous_local_endpoint_builds_without_auth():
    provider = LLMSpec(
        provider="openai-compatible",
        base_url="http://localhost:11434/v1",
        model="llama3",
        allow_anonymous=True,
    ).build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "http://localhost:11434/v1"
    assert provider.api_key is None
    assert provider.model == "llama3"


def test_compatible_endpoint_requires_a_key_or_anonymous():
    reasons, on_error = _reasons()
    provider = LLMSpec(
        provider="openai-compatible",
        base_url="http://localhost:11434/v1",
    ).build(on_error=on_error)
    assert provider is None
    assert reasons == ["missing_key"]

    reasons, on_error = _reasons()
    provider = LLMSpec(provider="openai-compatible").build(on_error=on_error)
    assert provider is None
    assert reasons == ["missing_base_url"]


def test_unknown_provider_is_reported():
    reasons, on_error = _reasons()
    assert LLMSpec(provider="nope").build(on_error=on_error) is None
    assert reasons == ["unknown_provider"]


def test_api_key_is_not_in_repr():
    assert "sk-secret" not in repr(LLMSpec(provider="openai", api_key="sk-secret"))


def test_invalid_values_raise():
    with pytest.raises(ValueError):
        LLMSpec(timeout=0)
    with pytest.raises(ValueError):
        LLMSpec(retry_attempts=0)
    with pytest.raises(ValueError):
        LLMSpec(provider=" ")


def test_openrouter_uses_its_defaults_and_fast_mode():
    provider = LLMSpec(provider="openrouter", api_key="sk-or").build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "https://openrouter.ai/api/v1"
    assert provider.model == "deepseek/deepseek-v4-flash"
    assert provider._extra_body == {"reasoning": {"enabled": False}}


def test_openai_anonymous_uses_the_compatible_client():
    provider = LLMSpec(
        provider="openai",
        base_url="http://localhost:8000/v1",
        allow_anonymous=True,
    ).build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "http://localhost:8000/v1"
    assert provider.api_key is None


def test_anthropic_uses_its_native_defaults(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    provider = LLMSpec(
        provider="anthropic",
        api_key="sk-ant",
        model="claude-sonnet-4",
    ).build()
    from reactifact.providers import AnthropicProvider

    assert isinstance(provider, AnthropicProvider)
    assert provider.model == "claude-sonnet-4"
    assert provider.base_url == "https://api.anthropic.com/v1"
    assert provider._headers["x-api-key"] == "sk-ant"


def test_anthropic_without_key_is_reported(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reasons, on_error = _reasons()
    assert LLMSpec(provider="anthropic").build(on_error=on_error) is None
    assert reasons == ["missing_key"]


def test_anthropic_can_override_auth_header(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    provider = LLMSpec(
        provider="anthropic",
        api_key="sk-ant",
        auth_header="X-Custom-Key",
        auth_scheme="Token",
    ).build()
    from reactifact.providers import AnthropicProvider

    assert isinstance(provider, AnthropicProvider)
    assert provider._headers["x-custom-key"] == "Token sk-ant"


@pytest.mark.parametrize(
    "name",
    [
        "openai",
        "openrouter",
        "anthropic",
        "gemini",
        "cerebras",
        "deepseek",
        "fireworks",
        "github-models",
        "groq",
        "mistral",
        "nvidia",
        "perplexity",
        "qwen",
        "together",
        "xai",
        "zai",
    ],
)
def test_every_chat_factory_provider_builds(name):
    provider = LLMSpec(provider=name, api_key="sk-test").build()
    assert provider is not None


def test_azure_builds_from_endpoint_and_deployment():
    provider = LLMSpec(
        provider="azure",
        base_url="https://example.openai.azure.com",
        model="my-deployment",
        api_key="sk-azure",
    ).build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "https://example.openai.azure.com"
    assert provider.model == "my-deployment"


def test_ollama_needs_no_key():
    provider = LLMSpec(provider="ollama", model="qwen2.5").build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.api_key is None


@pytest.mark.parametrize(
    ("alias", "target"),
    [
        ("claude", "anthropic"),
        ("google", "gemini"),
        ("github", "github-models"),
        ("nvidia-nim", "nvidia"),
    ],
)
def test_provider_aliases_resolve(alias, target):
    a = LLMSpec(provider=alias, api_key="sk-test").build()
    b = LLMSpec(provider=target, api_key="sk-test").build()
    assert type(a) is type(b)


def test_provider_is_inferred_from_base_url():
    openrouter = LLMSpec(
        base_url="https://openrouter.ai/api/v1",
        model="deepseek/deepseek-v3.2",
        api_key="sk-or",
    ).build()
    assert isinstance(openrouter, OpenAICompatProvider)
    assert openrouter.base_url == "https://openrouter.ai/api/v1"

    ollama = LLMSpec(
        base_url="http://localhost:11434/v1",
        model="qwen2.5:7b",
    ).build()
    assert isinstance(ollama, OpenAICompatProvider)
    assert ollama.base_url == "http://localhost:11434/v1"
    assert ollama.api_key is None


def test_custom_provider_is_an_openai_compatible_alias():
    provider = LLMSpec(
        provider="custom",
        base_url="http://gateway:4000/v1",
        model="my-model",
        api_key="sk-test",
    ).build()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "http://gateway:4000/v1"


def test_build_required_raises_with_the_reason(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from reactifact.providers import ProviderConfigError

    with pytest.raises(ProviderConfigError) as caught:
        LLMSpec(provider="openai").build_required()
    assert caught.value.reason == "missing_key"
    assert "missing_key" in str(caught.value)


def test_from_mapping_reads_a_prefixed_settings_mapping():
    from pydantic import SecretStr

    spec = LLMSpec.from_mapping(
        {
            "llm_provider": "openrouter",
            "llm_model": "deepseek/deepseek-v3.2",
            "llm_api_key": SecretStr("sk-or"),
            "llm_timeout_seconds": 7.5,
            "llm_max_tokens": 512,
            "unrelated": "ignored",
        },
        prefix="llm_",
    )
    assert spec is not None
    assert spec.provider == "openrouter"
    assert spec.timeout == 7.5
    assert spec.max_tokens == 512
    provider = spec.build_required()
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.api_key == "sk-or"


def test_from_mapping_returns_none_for_an_empty_profile():
    assert (
        LLMSpec.from_mapping({"llm_provider": "", "llm_model": ""}, prefix="llm_")
        is None
    )


def test_from_env_uses_the_requested_prefix(monkeypatch):
    monkeypatch.setenv("TEST_LLM_PROVIDER", "openai")
    monkeypatch.setenv("TEST_LLM_MODEL", "test-model")
    monkeypatch.setenv("TEST_LLM_API_KEY", "sk-test")
    spec = LLMSpec.from_env(prefix="TEST_LLM_")
    assert spec is not None
    assert spec.provider == "openai"
    assert spec.model == "test-model"
    assert spec.build_required().api_key == "sk-test"


def test_describe_does_not_expose_the_api_key():
    spec = LLMSpec(provider="openai", model="gpt-test", api_key="sk-secret")
    described = spec.describe()
    assert described["has_api_key"] is True
    assert "sk-secret" not in repr(described)


def test_from_mapping_does_not_configure_from_a_key_alone():
    assert LLMSpec.from_mapping({"llm_api_key": "sk-only"}, prefix="llm_") is None
    assert (
        LLMSpec.from_mapping({"llm_api_key_env": "OPENROUTER_API_KEY"}, prefix="llm_")
        is None
    )


def test_describe_exposes_operational_fields_without_the_key():
    spec = LLMSpec(
        provider="openai",
        model="gpt-test",
        api_key="sk-secret",
        timeout=12.5,
        retry_attempts=2,
        max_tokens=512,
        temperature=0.2,
        stream_usage=False,
    )
    described = spec.describe()
    assert described["configured"] is True
    assert described["timeout"] == 12.5
    assert described["retry_attempts"] == 2
    assert described["max_tokens"] == 512
    assert described["temperature"] == 0.2
    assert described["stream_usage"] is False
    assert "sk-secret" not in repr(described)


def test_from_mapping_accepts_settings_aliases():
    spec = LLMSpec.from_mapping(
        {
            "provider": "custom",
            "base_url": "http://localhost/v1",
            "model_name": "model-alias",
            "api_token": "sk-token",
            "api_token_env": "LLM_TOKEN",
        }
    )
    assert spec is not None
    assert spec.model == "model-alias"
    assert spec.api_key == "sk-token"
    assert spec.api_key_env == "LLM_TOKEN"


def test_from_mapping_prefers_canonical_names_over_aliases():
    spec = LLMSpec.from_mapping(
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
