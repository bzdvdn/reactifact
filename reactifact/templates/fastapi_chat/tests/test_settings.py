from __future__ import annotations

import pytest
from app.bootstrap import build_budget, build_run_config, build_trace_store
from app.config import Settings
from app.llm import build_llm
from pydantic import SecretStr
from reactifact.providers.chat import OpenAICompatProvider


def _settings(**overrides) -> Settings:
    values = {"auth_token": SecretStr("test"), **overrides}
    return Settings(**values)


def test_provider_is_inferred_from_the_base_url():
    settings = _settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_model="deepseek/deepseek-v3.2",
        llm_api_key=SecretStr("key"),
    )
    provider = build_llm(settings)
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "https://openrouter.ai/api/v1"
    assert provider.model == "deepseek/deepseek-v3.2"


def test_explicit_provider_wins_over_the_endpoint():
    settings = _settings(
        llm_provider="openai",
        llm_base_url="https://gateway.example/v1",
        llm_model="my-model",
        llm_api_key=SecretStr("key"),
    )
    provider = build_llm(settings)
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "https://gateway.example/v1"


def test_llm_profile_needs_both_base_url_and_model():
    with pytest.raises(ValueError, match="set together"):
        _settings(llm_base_url="https://gateway.example/v1")
    with pytest.raises(ValueError, match="set together"):
        _settings(llm_model="my-model")


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="APP_LLM_PROVIDER"):
        _settings(llm_provider="not-a-provider")


def test_configured_profile_requires_an_api_key():
    settings = _settings(
        llm_base_url="https://gateway.example/v1",
        llm_model="my-model",
    )
    with pytest.raises(ValueError, match="APP_LLM_API_KEY"):
        settings.validate_runtime()


def test_unconfigured_profile_is_offline():
    assert build_llm(_settings()) is None


def test_budget_comes_from_settings():
    settings = _settings(
        budget_max_runs=7,
        budget_max_seconds=3.5,
        budget_max_tool_calls=2,
        budget_max_tokens=99,
        budget_max_cost=0.25,
    )
    budget = build_budget(settings)
    assert budget.max_runs == 7
    assert budget.max_seconds == 3.5
    assert budget.max_tool_calls == 2
    assert budget.max_tokens == 99
    assert budget.max_cost == 0.25


def test_run_config_carries_budget_tracing_and_concurrency(tmp_path):
    settings = _settings(
        budget_max_runs=5,
        chat_max_concurrency=3,
        trace_path=str(tmp_path / "traces.db"),
    )
    config = build_run_config(settings, build_trace_store(settings))

    assert config.budget is not None and config.budget.max_runs == 5
    assert config.max_concurrency == 3
    assert config.tracer is not None

    settings = _settings(
        tracing_enabled=False,
        trace_path=str(tmp_path / "off.db"),
    )
    assert build_run_config(settings, build_trace_store(settings)).tracer is None


def test_prod_rejects_in_memory_sessions_and_missing_auth():
    with pytest.raises(ValueError, match="APP_AUTH_TOKEN"):
        Settings(env="prod").validate_runtime()

    settings = _settings(env="prod", session_backend="memory")
    with pytest.raises(ValueError, match="session_backend=memory"):
        settings.validate_runtime()
