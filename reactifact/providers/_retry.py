"""Shared network-retry helper for HTTP-based provider calls.

Every `complete()` implementation in this package hits the same class of
transient failures (rate limits, 408/429, 5xx, connection resets/timeouts) and,
before this module, retried none of them — a single blip failed the call
outright. Not in `contracts.py`: the core stays free of the httpx dependency
(see that module's docstring); this lives in the `providers` package instead
and is imported by the concrete implementations that need it.

`with_retry()` is for atomic calls (`complete`, embeddings, media fetch/generate).
`with_stream_retry()` retries a streaming call only while it has not yielded a
chunk yet: after the first chunk reaches the caller, a restart would duplicate
already-consumed text, so the error propagates instead. Retries honour a
numeric or HTTP-date `Retry-After` (capped), add jitter to exponential backoff,
and never retry client/auth 4xx responses.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TypeVar

import httpx

T = TypeVar("T")

#: HTTP statuses worth retrying: request timeout, rate limit and every 5xx.
RETRYABLE_STATUS = frozenset({408, 429, *range(500, 600)})
#: A malicious/misconfigured Retry-After must not stall a turn for hours.
MAX_RETRY_AFTER_SECONDS = 60.0


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    value = raw.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())


def _retry_delay(
    attempt: int,
    base_delay: float,
    response: httpx.Response | None = None,
) -> float:
    if response is not None:
        retry_after = _retry_after_seconds(response)
        if retry_after is not None:
            return min(retry_after, MAX_RETRY_AFTER_SECONDS)
    base: float = max(0.0, float(base_delay)) * (2.0**attempt)
    if base <= 0:
        return 0.0
    jitter: float = float(random.uniform(0.0, base * 0.1))
    return base + jitter


async def with_retry(
    call: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
) -> T:
    """Retries `call` on transient HTTP failures with exponential backoff.

    Retries `httpx.TransportError` (connection reset, timeout, DNS...) and
    `httpx.HTTPStatusError` whose status is retryable (408, 429, 5xx); any other
    exception — including a non-retryable 4xx — propagates on the first attempt.
    `attempts=1` disables retrying entirely. A `Retry-After` header overrides
    the exponential delay for that retry (capped at `MAX_RETRY_AFTER_SECONDS`).
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    for attempt in range(attempts):
        try:
            return await call()
        except httpx.HTTPStatusError as exc:
            retryable = exc.response.status_code in RETRYABLE_STATUS
            if not retryable or attempt + 1 >= attempts:
                raise
            delay = _retry_delay(attempt, base_delay, exc.response)
        except httpx.TransportError:
            if attempt + 1 >= attempts:
                raise
            delay = _retry_delay(attempt, base_delay)
        await asyncio.sleep(delay)
    raise AssertionError("unreachable: loop always returns or raises")


async def with_stream_retry(
    factory: Callable[[], AsyncIterator[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.5,
) -> AsyncIterator[T]:
    """Retries opening/reading a stream until its first chunk is yielded."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    for attempt in range(attempts):
        yielded = False
        try:
            async for item in factory():
                yielded = True
                yield item
            return
        except httpx.HTTPStatusError as exc:
            retryable = exc.response.status_code in RETRYABLE_STATUS
            if yielded or not retryable or attempt + 1 >= attempts:
                raise
            delay = _retry_delay(attempt, base_delay, exc.response)
        except httpx.TransportError:
            if yielded or attempt + 1 >= attempts:
                raise
            delay = _retry_delay(attempt, base_delay)
        await asyncio.sleep(delay)
    raise AssertionError("unreachable: loop always yields, returns or raises")


__all__ = [
    "MAX_RETRY_AFTER_SECONDS",
    "RETRYABLE_STATUS",
    "with_retry",
    "with_stream_retry",
]
