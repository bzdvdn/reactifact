"""Tail-sampling policy and provider failover routing."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.routing import RouterLLM, retryable_only
from reactifact.tracing import RunTrace
from reactifact.tracing.sampling import SamplingPolicy, keep_trace


def test_sampling_policy_and_keep_trace() -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        SamplingPolicy(rate=1.1)
    with pytest.raises(ValueError, match="between 0 and 1"):
        SamplingPolicy(rate=-0.1)

    completed = RunTrace(id="run-42", outcome="completed")
    failed = RunTrace(id="run-43", outcome="failed")
    policy = SamplingPolicy(rate=0.0)
    assert policy.should_sample(failed) is True
    assert policy.should_sample(completed) is False
    assert (
        SamplingPolicy(rate=0.0, always_on_error=False).should_sample(failed) is False
    )
    assert SamplingPolicy(rate=1.0).should_sample(completed) is True
    predicate = SamplingPolicy(rate=0.0, always_if=lambda trace: trace.id == "keep")
    assert predicate.should_sample(RunTrace(id="keep", outcome="completed")) is True
    assert predicate.should_sample(RunTrace(id="drop", outcome="completed")) is False

    # Deterministic filtering: same id always yields the same result.
    middle = SamplingPolicy(rate=0.5)
    decisions = {middle.should_sample(completed) for _ in range(5)}
    assert len(decisions) == 1

    assert keep_trace(failed, None) is True
    assert keep_trace(failed, True) is True
    assert keep_trace(failed, False) is False
    assert keep_trace(failed, policy) is True
    assert keep_trace(completed, lambda trace: trace.outcome == "completed") is True
    assert keep_trace(completed, lambda trace: False) is False


class FailingProvider(LLMProvider):
    model = "first-model"

    def __init__(
        self,
        error: BaseException | None = None,
        *,
        chunk_before_error: bool = False,
        closed: list[str] | None = None,
    ) -> None:
        self.error = error or RuntimeError("provider down")
        self.chunk_before_error = chunk_before_error
        self.calls = 0
        self.closed = closed

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        raise self.error

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.calls += 1
        if self.chunk_before_error:
            yield LLMResponseChunk(text="partial")
        raise self.error

    async def aclose(self) -> None:
        if self.closed is not None:
            self.closed.append("first")


class WorkingProvider(LLMProvider):
    model = "second-model"

    def __init__(self, text: str = "ok") -> None:
        self.text = text
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=self.text)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        self.calls += 1
        yield LLMResponseChunk(text=self.text)
        yield LLMResponseChunk(text="!", finish_reason="stop")


def _request() -> LLMRequest:
    return LLMRequest(messages=[Message.user("hi")])


async def _collect_stream(router: RouterLLM) -> list[str]:
    return [chunk.text async for chunk in router.stream(_request())]


def test_router_complete_failover_predicate_and_close() -> None:
    with pytest.raises(ValueError, match="at least one provider"):
        RouterLLM([])

    first = FailingProvider()
    second = WorkingProvider("answer")
    fallbacks: list[tuple[str, str]] = []
    router = RouterLLM(
        [first, second],
        on_fallback=lambda provider, exc: fallbacks.append(
            (getattr(provider, "model", ""), str(exc))
        ),
    )
    assert router.providers == [first, second]
    assert router.model == "first-model"
    result = asyncio.run(router.complete(_request()))
    assert result.text == "answer"
    assert first.calls == 1 and second.calls == 1
    assert fallbacks == [("first-model", "provider down")]

    # No-fallback predicate stops on the first provider's error.
    third = WorkingProvider("never")
    strict = RouterLLM(
        [FailingProvider(ValueError("bad")), third], should_fallback=lambda _e: False
    )
    with pytest.raises(ValueError, match="bad"):
        asyncio.run(strict.complete(_request()))
    assert third.calls == 0

    # The final provider's error propagates when all fail.
    last_error = RuntimeError("last down")
    all_bad = RouterLLM(
        [FailingProvider(RuntimeError("first")), FailingProvider(last_error)]
    )
    with pytest.raises(RuntimeError, match="last down"):
        asyncio.run(all_bad.complete(_request()))

    closed: list[str] = []
    closing = RouterLLM([FailingProvider(closed=closed), WorkingProvider()])
    asyncio.run(closing.aclose())
    assert closed == ["first"]


def test_router_stream_failover_only_before_first_chunk() -> None:
    first = FailingProvider()
    second = WorkingProvider("ok")
    router = RouterLLM([first, second])
    assert asyncio.run(_collect_stream(router)) == ["ok", "!"]
    assert first.calls == 1 and second.calls == 1

    # Once a chunk is emitted, a failure propagates instead of mixing providers.
    partial = FailingProvider(chunk_before_error=True)
    untouched = WorkingProvider("never")
    with pytest.raises(RuntimeError, match="provider down"):
        asyncio.run(_collect_stream(RouterLLM([partial, untouched])))
    assert untouched.calls == 0

    # Stream predicate false prevents fallback.
    third = WorkingProvider("never")
    strict = RouterLLM(
        [FailingProvider(RuntimeError("no")), third], should_fallback=lambda _e: False
    )
    with pytest.raises(RuntimeError, match="no"):
        asyncio.run(_collect_stream(strict))
    assert third.calls == 0

    # All streaming providers failing propagates the final error.
    last_error = RuntimeError("final stream")
    bad = RouterLLM([FailingProvider(RuntimeError("one")), FailingProvider(last_error)])
    with pytest.raises(RuntimeError, match="final stream"):
        asyncio.run(_collect_stream(bad))


def test_retryable_only_classification() -> None:
    request = httpx.Request("GET", "https://example.test")
    assert retryable_only(httpx.TransportError("down")) is True
    assert retryable_only(httpx.TimeoutException("slow")) is True
    for status, expected in ((429, True), (500, True), (400, False), (401, False)):
        response = httpx.Response(status, request=request)
        assert (
            retryable_only(
                httpx.HTTPStatusError("bad", request=request, response=response)
            )
            is expected
        )
    assert retryable_only(ValueError("other")) is False
