"""with_retry (reactifact.providers._retry): transient-failure retry/backoff."""

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from reactifact.providers._retry import (
    MAX_RETRY_AFTER_SECONDS,
    RETRYABLE_STATUS,
    with_retry,
    with_stream_retry,
)


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://example.test")
    response = httpx.Response(status, request=request)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    raise AssertionError("expected raise_for_status to raise")  # pragma: no cover


def test_succeeds_on_first_try_without_sleeping(monkeypatch):
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        return "ok"

    async def fail_if_called(*_a, **_kw):
        raise AssertionError("with_retry slept despite succeeding on the first try")

    monkeypatch.setattr(asyncio, "sleep", fail_if_called)
    result = asyncio.run(with_retry(call))
    assert result == "ok"
    assert calls == 1


def test_retries_transport_error_then_succeeds(monkeypatch):
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("boom")
        return "ok"

    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    result = asyncio.run(with_retry(call))
    assert result == "ok"
    assert calls == 2


def test_retries_retryable_status_then_succeeds(monkeypatch):
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise _status_error(429)
        return "ok"

    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    result = asyncio.run(with_retry(call))
    assert result == "ok"
    assert calls == 2


def test_does_not_retry_non_retryable_status():
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        raise _status_error(401)

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        asyncio.run(with_retry(call))
    assert excinfo.value.response.status_code == 401
    assert calls == 1  # no retry attempted


def test_raises_after_exhausting_attempts(monkeypatch):
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("still down")

    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(with_retry(call, attempts=3))
    assert calls == 3


def test_attempts_one_disables_retry():
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        raise _status_error(500)

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(with_retry(call, attempts=1))
    assert calls == 1


def test_retryable_status_set_is_timeout_rate_limit_and_all_server_errors():
    expected = {408, 429, *range(500, 600)}
    assert expected == RETRYABLE_STATUS


def test_retries_408_and_every_5xx_including_529_and_520(monkeypatch):
    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    for status in (408, 501, 507, 520, 529, 599):
        calls = [0]

        async def call(status=status, calls=calls):
            calls[0] += 1
            if calls[0] == 1:
                raise _status_error(status)
            return "ok"

        assert asyncio.run(with_retry(call)) == "ok"
        assert calls == [2]


def test_retry_after_seconds_overrides_backoff_and_is_capped(monkeypatch):
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    calls = 0

    async def call_retry_after():
        nonlocal calls
        calls += 1
        if calls == 1:
            request = httpx.Request("POST", "http://example.test")
            response = httpx.Response(
                429, headers={"Retry-After": "2.5"}, request=request
            )
            response.raise_for_status()
        return "ok"

    assert asyncio.run(with_retry(call_retry_after, attempts=2)) == "ok"
    assert delays[-1] == 2.5

    calls = 0

    async def call_capped():
        nonlocal calls
        calls += 1
        if calls == 1:
            request = httpx.Request("POST", "http://example.test")
            response = httpx.Response(
                503, headers={"Retry-After": "999"}, request=request
            )
            response.raise_for_status()
        return "ok"

    assert asyncio.run(with_retry(call_capped, attempts=2)) == "ok"
    assert delays[-1] == MAX_RETRY_AFTER_SECONDS


def test_retry_after_accepts_an_http_date(monkeypatch):
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=5), usegmt=True)
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        if calls == 1:
            request = httpx.Request("POST", "http://example.test")
            response = httpx.Response(
                429, headers={"Retry-After": when}, request=request
            )
            response.raise_for_status()
        return "ok"

    assert asyncio.run(with_retry(call, attempts=2)) == "ok"
    assert 0.0 <= delays[-1] <= 5.0


def test_exponential_backoff_includes_jitter(monkeypatch):
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    calls = 0

    async def call():
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise httpx.ConnectError("boom")
        return "ok"

    assert asyncio.run(with_retry(call, attempts=3, base_delay=0.5)) == "ok"
    assert 0.5 <= delays[0] <= 0.55
    assert 1.0 <= delays[1] <= 1.1


def test_stream_retry_retries_only_before_the_first_chunk(monkeypatch):
    async def no_sleep(*_a, **_kw):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    calls = 0

    async def factory():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("down before first chunk")
        yield "a"
        yield "b"

    async def collect():
        return [item async for item in with_stream_retry(factory)]

    assert asyncio.run(collect()) == ["a", "b"]
    assert calls == 2

    calls = 0

    async def midstream_failure():
        nonlocal calls
        calls += 1
        yield "first"
        raise httpx.ConnectError("mid-stream failure")

    async def fail_after_first():
        with pytest.raises(httpx.ConnectError, match="mid-stream"):
            async for _ in with_stream_retry(midstream_failure):
                pass

    asyncio.run(fail_after_first())
    assert calls == 1  # never restarted after yielding a chunk
