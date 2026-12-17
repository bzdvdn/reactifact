"""Knowledge HttpClient retry statuses stay aligned with provider retries."""

from __future__ import annotations

import asyncio

import httpx
from reactifact.knowledge.http import HttpClient


def _request_once(status: int) -> tuple[dict, int]:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(status, text="busy")
        return httpx.Response(200, json={"ok": True})

    client = HttpClient(
        "https://api.example",
        retries=1,
        retry_backoff=0,
        transport=httpx.MockTransport(handler),
    )

    async def scenario() -> dict:
        try:
            return await client.request("GET", "/items")
        finally:
            await client.aclose()

    return asyncio.run(scenario()), calls["n"]


def test_http_client_retries_408_and_every_5xx(monkeypatch):
    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    for status in (408, 501, 520, 529, 599):
        body, calls = _request_once(status)
        assert body == {"ok": True}
        assert calls == 2


def test_http_client_does_not_retry_a_non_retryable_400(monkeypatch):
    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad request")

    client = HttpClient(
        "https://api.example",
        retries=2,
        retry_backoff=0,
        transport=httpx.MockTransport(handler),
    )

    async def scenario() -> None:
        try:
            await client.request("GET", "/items")
        except Exception:
            pass
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert calls["n"] == 1
