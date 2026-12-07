from __future__ import annotations

import pytest
from app.config import Settings
from app.main import serve
from app.models import Report, Tick
from app.runner import build_app, run_once
from pydantic import SecretStr
from reactifact.providers.chat import OpenAICompatProvider


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        env="dev",
        run_once=True,
        interval_seconds=0.01,
        trace_path=str(tmp_path / "traces.db"),
    )


def test_run_once_writes_an_offline_report(settings):
    import asyncio

    report = asyncio.run(run_once(settings, 7))
    assert report is not None
    assert report.sequence == 7
    assert "no LLM configured" in report.text
    assert report.source == "offline"


def test_serve_once_stops_after_one_tick(settings):
    import asyncio

    assert asyncio.run(serve(settings)) == 1


def test_provider_is_inferred_from_the_base_url():
    settings = Settings(
        llm_base_url="https://openrouter.ai/api/v1",
        llm_model="deepseek/deepseek-v3.2",
        llm_api_key=SecretStr("key"),
    )
    from app.llm import build_llm

    provider = build_llm(settings)
    assert isinstance(provider, OpenAICompatProvider)
    assert provider.base_url == "https://openrouter.ai/api/v1"


def test_llm_profile_needs_both_base_url_and_model():
    with pytest.raises(ValueError, match="set together"):
        Settings(llm_base_url="https://gateway.example/v1")


def test_configured_profile_requires_an_api_key():
    settings = Settings(
        llm_base_url="https://gateway.example/v1",
        llm_model="my-model",
    )
    with pytest.raises(ValueError, match="APP_LLM_API_KEY"):
        settings.validate_runtime()


def test_run_once_closes_the_trace_store(settings, monkeypatch):
    import asyncio

    from reactifact.tracing import TraceStore

    closed: list[bool] = []
    original = TraceStore.close

    def close(self) -> None:
        closed.append(True)
        original(self)

    monkeypatch.setattr(TraceStore, "close", close)
    asyncio.run(run_once(settings, 8))

    assert closed


def test_build_app_is_the_single_composition_root(settings):
    app = build_app(settings)
    assert app.pipeline.seed_types == (Tick,)
    assert app.pipeline.terminal_types == (Report,)
    app.close()
