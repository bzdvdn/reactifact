"""Provider wrappers that space call starts at a minimum interval.

Rate limits are a property of the provider, not of the layer that batches work:
`reactifact.knowledge` decides batch sizes, while `PacedEmbedder`/`PacedLLM`
decide how often a request may start. `EmbeddingSpec(min_interval=...)` and
`LLMSpec(min_interval=...)` apply these wrappers in `build()`.

`min_interval` spaces the **starts** of calls; concurrent calls are allowed and
only their start times are staggered. One OpenAI-compatible `embed()` performs
one HTTP request, so for embeddings this is the request interval. Retries keep
their own backoff (`with_retry`); this wrapper does not pace them.

The wrappers are provider-agnostic and work with any `EmbeddingProvider` or
`LLMProvider`, including a custom one:

    from reactifact.providers import PacedEmbedder

    embedder = PacedEmbedder(inner, min_interval=1.0)
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from .contracts import (
    EmbeddingProvider,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)


class _Pacer:
    """A monotonic minimum-interval gate shared by one wrapper instance.

    `clock`/`sleep` exist for deterministic tests; production uses the running
    loop's monotonic clock and `asyncio.sleep`.
    """

    def __init__(
        self,
        min_interval: float,
        *,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_start = 0.0

    async def wait(self) -> None:
        """Reserve the next start slot and sleep until it is due."""
        if self.min_interval <= 0:
            return
        loop = asyncio.get_running_loop()
        clock = self._clock or loop.time
        sleep = self._sleep or asyncio.sleep
        async with self._lock:
            now = clock()
            delay = self._next_start - now
            self._next_start = max(now, self._next_start) + self.min_interval
        if delay > 0:
            await sleep(delay)


class PacedEmbedder(EmbeddingProvider):
    """Serialize embedding call starts at a provider-friendly interval."""

    def __init__(
        self,
        inner: EmbeddingProvider,
        *,
        min_interval: float = 0.0,
        _pacer: _Pacer | None = None,
    ):
        self._inner = inner
        self._pacer = _pacer or _Pacer(min_interval)
        self.min_interval = self._pacer.min_interval

    async def embed(self, texts: list[str]) -> list[list[float]]:
        await self._pacer.wait()
        return await self._inner.embed(texts)

    async def aclose(self) -> None:
        aclose = getattr(self._inner, "aclose", None)
        if aclose is not None:
            await aclose()

    def __getattr__(self, name: str) -> Any:
        # `model`, provider knobs — forward everything else.
        return getattr(self._inner, name)


class PacedLLM(LLMProvider):
    """Serialize chat call starts at a provider-friendly interval."""

    def __init__(
        self,
        inner: LLMProvider,
        *,
        min_interval: float = 0.0,
        _pacer: _Pacer | None = None,
    ):
        self._inner = inner
        self._pacer = _pacer or _Pacer(min_interval)
        self.min_interval = self._pacer.min_interval

    async def complete(self, request: LLMRequest) -> LLMResponse:
        await self._pacer.wait()
        return await self._inner.complete(request)

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        return self._stream(request)

    async def _stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        await self._pacer.wait()
        async for chunk in self._inner.stream(request):
            yield chunk

    async def aclose(self) -> None:
        aclose = getattr(self._inner, "aclose", None)
        if aclose is not None:
            await aclose()

    def __getattr__(self, name: str) -> Any:
        # `model`, provider knobs — forward everything else.
        return getattr(self._inner, name)


__all__ = ["PacedEmbedder", "PacedLLM"]
