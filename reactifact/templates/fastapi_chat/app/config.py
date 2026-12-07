"""Application settings — the single source of truth for app wiring.

Every budget, provider profile, store path and chat knob is read from here; the
bootstrap layer never hardcodes a vendor model or a `Budget(...)`.
"""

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
    debug: bool = False
    log_level: str = "INFO"
    cors_origins: str = ""

    # ── auth placeholder (replace with JWT/OIDC in a real app) ──────────
    auth_token: SecretStr | None = None
    auth_user_id: str = "demo"
    auth_username: str = "demo"
    auth_capabilities: str = "user"

    # ── LLM profile ─────────────────────────────────────────────────────
    # Leave base_url/model empty for offline mode. `provider` is optional:
    # openrouter/ollama are inferred from the base URL, everything else is
    # treated as an OpenAI-compatible endpoint.
    llm_provider: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr | None = None
    llm_temperature: float = 0.0
    llm_max_tokens: int = 2048
    llm_timeout_seconds: float = 60.0
    llm_proxy: str = ""
    llm_retry_attempts: int = 3

    # ── Budget (per turn) ───────────────────────────────────────────────
    budget_max_runs: int | None = 120
    budget_max_iterations: int | None = 100
    budget_max_seconds: float | None = 120.0
    budget_max_tool_calls: int | None = 12
    budget_max_tokens: int | None = 120_000
    budget_max_cost: float | None = 0.50

    # ── Groups / chat ───────────────────────────────────────────────────
    agent_timeout_seconds: float | None = 60.0
    chat_max_concurrency: int = 4
    chat_memory_keep: int | None = 20
    chat_memory_commits: int | None = 500
    chat_session_save_policy: Literal["per_commit", "per_turn"] = "per_commit"
    fallback_reply: str = (
        "No answer was produced. Configure APP_LLM_* or check the server logs."
    )
    tracing_enabled: bool = True
    contracts_enabled: bool = True

    # ── Stores ──────────────────────────────────────────────────────────
    session_backend: Literal["memory", "file", "sqlite", "postgres"] = "sqlite"
    session_path: str = "./data/sessions.db"
    session_url: str | None = None
    trace_backend: Literal["sqlite"] = "sqlite"
    trace_path: str = "./data/traces.db"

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
        """Fail fast on configurations that must not reach production."""
        if self.auth_token is None:
            raise ValueError("APP_AUTH_TOKEN must be set (replace with real auth)")
        if (
            self.llm_configured
            and self.llm_provider != "ollama"
            and not (self.llm_api_key and self.llm_api_key.get_secret_value())
        ):
            raise ValueError(
                "APP_LLM_API_KEY is required for the configured LLM profile"
            )
        if self.env == "prod":
            if self.session_backend == "memory":
                raise ValueError("session_backend=memory is not allowed in prod")
            if self.trace_backend == "sqlite" and self.trace_path == ":memory:":
                raise ValueError("trace_backend=:memory: is not allowed in prod")

    @property
    def capabilities(self) -> tuple[str, ...]:
        return tuple(c.strip() for c in self.auth_capabilities.split(",") if c.strip())

    @property
    def cors_origin_list(self) -> list[str]:
        return [c.strip() for c in self.cors_origins.split(",") if c.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
