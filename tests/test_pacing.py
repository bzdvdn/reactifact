"""Paced provider wrappers and their spec wiring."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    PacedEmbedder,
    PacedLLM,
)
from reactifact.providers.embedding_spec import EmbeddingSpec
from reactifact.providers.pacing import _Pacer
from reactifact.providers.spec import LLMSpec


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


class FakeEmbedder:
    model = "fake-embedder"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.closed = False

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [[1.0] for _ in texts]

    async def aclose(self) -> None:
        self.closed = True


class FakeLLM(LLMProvider):
    def __init__(self) -> None:
        self.completions = 0
        self.streams = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.completions += 1
        return LLMResponse(text="ok")

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.streams += 1
        yield LLMResponseChunk(text="ok", finish_reason="stop")


def _pacer(interval: float, clock: FakeClock) -> _Pacer:
    return _Pacer(interval, clock=clock.time, sleep=clock.sleep)


def test_pacer_spaces_call_starts() -> None:
    clock = FakeClock()
    pacer = _pacer(1.0, clock)

    async def run() -> None:
        for _ in range(3):
            await pacer.wait()

    asyncio.run(run())

    assert clock.sleeps == [1.0, 1.0]
    assert clock.now == 2.0


def test_zero_interval_never_sleeps() -> None:
    clock = FakeClock()
    pacer = _pacer(0.0, clock)

    async def run() -> None:
        for _ in range(3):
            await pacer.wait()

    asyncio.run(run())

    assert clock.sleeps == []


def test_concurrent_waits_are_staggered() -> None:
    clock = FakeClock()
    pacer = _pacer(1.0, clock)

    async def run() -> None:
        await asyncio.gather(pacer.wait(), pacer.wait())

    asyncio.run(run())

    assert clock.sleeps == [1.0]


def test_paced_embedder_paces_and_forwards() -> None:
    clock = FakeClock()
    inner = FakeEmbedder()
    embedder = PacedEmbedder(inner, _pacer=_pacer(1.0, clock))

    async def run() -> None:
        await embedder.embed(["a"])
        await embedder.embed(["b"])
        await embedder.aclose()

    asyncio.run(run())

    assert inner.calls == [["a"], ["b"]]
    assert clock.sleeps == [1.0]
    assert embedder.model == "fake-embedder"
    assert inner.closed


def test_paced_llm_paces_complete_and_stream() -> None:
    clock = FakeClock()
    inner = FakeLLM()
    llm = PacedLLM(inner, _pacer=_pacer(1.0, clock))

    async def run() -> None:
        await llm.complete(LLMRequest(messages=[]))
        async for _ in llm.stream(LLMRequest(messages=[])):
            pass

    asyncio.run(run())

    assert inner.completions == 1
    assert inner.streams == 1
    assert clock.sleeps == [1.0]


def test_embedding_spec_wraps_a_positive_interval() -> None:
    spec = EmbeddingSpec(
        provider="custom",
        model="m",
        base_url="http://127.0.0.1:1/v1",
        api_key="test",
        min_interval=0.5,
    )

    provider = spec.build()

    assert isinstance(provider, PacedEmbedder)
    assert provider.min_interval == 0.5
    asyncio.run(provider.aclose())


def test_embedding_spec_leaves_a_zero_interval_unwrapped() -> None:
    spec = EmbeddingSpec(
        provider="custom",
        model="m",
        base_url="http://127.0.0.1:1/v1",
        api_key="test",
    )

    provider = spec.build()

    assert provider is not None
    assert not isinstance(provider, PacedEmbedder)
    asyncio.run(provider.aclose())


def test_llm_spec_wraps_a_positive_interval() -> None:
    spec = LLMSpec(
        provider="custom",
        model="m",
        base_url="http://127.0.0.1:1/v1",
        allow_anonymous=True,
        min_interval=0.5,
    )

    provider = spec.build()

    assert isinstance(provider, PacedLLM)
    assert provider.min_interval == 0.5
    asyncio.run(provider.aclose())


def test_specs_validate_pacing_and_backoff() -> None:
    import pytest

    with pytest.raises(ValueError):
        LLMSpec(provider="openai", min_interval=-1)
    with pytest.raises(ValueError):
        LLMSpec(provider="openai", retry_backoff=-1)
    with pytest.raises(ValueError):
        EmbeddingSpec(provider="openai", min_interval=-1)
    with pytest.raises(ValueError):
        EmbeddingSpec(provider="openai", retry_backoff=-1)


def test_spec_describe_reports_pacing_and_backoff() -> None:
    spec = LLMSpec(
        provider="openai",
        model="m",
        min_interval=1.0,
        retry_backoff=0.25,
    )

    described = spec.describe()

    assert described["min_interval"] == 1.0
    assert described["retry_backoff"] == 0.25
