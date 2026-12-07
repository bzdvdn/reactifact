"""Daemon settings — budgets, the LLM profile and loop timing are configuration."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_", env_file=".env", extra="ignore"
    )

    env: Literal["dev", "prod"] = "dev"
    log_level: str = "INFO"
    service_name: str = "reactifact-daemon"

    # ── loop ────────────────────────────────────────────────────────────
    interval_seconds: float = 60.0
    run_once: bool = False

    # ── LLM profile ─────────────────────────────────────────────────────
    # Leave base_url/model empty for offline mode. `provider` is optional:
    # openrouter/ollama are inferred from the base URL, everything else is
    # treated as an OpenAI-compatible endpoint.
    llm_provider: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr | None = None
    llm_temperature: float = 0.0
    llm_max_tokens: int = 1024
    llm_timeout_seconds: float = 60.0
    llm_proxy: str = ""
    llm_retry_attempts: int = 3

    # ── budget (per tick) ───────────────────────────────────────────────
    budget_max_runs: int | None = 20
    budget_max_iterations: int | None = 10
    budget_max_seconds: float | None = 60.0
    budget_max_tool_calls: int | None = 4
    budget_max_tokens: int | None = 20_000
    budget_max_cost: float | None = 0.10

    # ── tracing/agent ───────────────────────────────────────────────────
    tracing_enabled: bool = True
    trace_path: str = "./data/traces.db"
    agent_timeout_seconds: float | None = 60.0
    principal_id: str = "daemon"

    @model_validator(mode="after")
    def normalize_llm_profile(self) -> Settings:
        provider = self.llm_provider.strip().lower()
        self.llm_provider = provider
        if provider not in {
            "",
            "openai",
            "openrouter",
            "ollama",
            "custom",
            "openai_compatible",
        }:
            raise ValueError(
                "APP_LLM_PROVIDER must be openai, openrouter, ollama, custom "
                "or openai_compatible (empty infers it from the base URL)"
            )
        if bool(self.llm_base_url) != bool(self.llm_model):
            raise ValueError(
                "APP_LLM_BASE_URL and APP_LLM_MODEL must be set together "
                "(leave both empty for offline mode)"
            )
        return self

    @property
    def llm_configured(self) -> bool:
        """Whether a complete LLM profile is configured."""
        return bool(self.llm_base_url and self.llm_model)

    def validate_runtime(self) -> None:
        if (
            self.llm_configured
            and self.llm_provider != "ollama"
            and not (self.llm_api_key and self.llm_api_key.get_secret_value())
        ):
            raise ValueError(
                "APP_LLM_API_KEY is required for the configured LLM profile"
            )
        if self.interval_seconds <= 0 and not self.run_once:
            raise ValueError("APP_INTERVAL_SECONDS must be > 0")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
