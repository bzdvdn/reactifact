"""`reactifact.routing` — provider failover: try providers in order, fall back
on failure (with an optional `should_fallback` predicate)."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from pydantic import BaseModel
from reactifact import Consume, Context
from reactifact._group import Group
from reactifact._step import Step, StepInvocation
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.resources import RuntimeResources
from reactifact.routing import RouterLLM, retryable_only
from reactifact.runtime import Runtime


class Boom(LLMProvider):
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.model = "boom"
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        raise self.exc

    async def stream(self, request: LLMRequest):
        raise self.exc
        yield  # pragma: no cover — makes this an async generator


class OK(LLMProvider):
    def __init__(self, text: str = "ok") -> None:
        self.text = text
        self.model = "ok"
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=self.text)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text=self.text)


def _req(text: str = "hi") -> LLMRequest:
    return LLMRequest(messages=[Message.user(text)])


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://provider.example/v1")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"{status}", request=request, response=response)


def test_falls_back_to_the_next_provider():
    async def go():
        primary = Boom(ConnectionError("down"))
        secondary = OK("second")
        seen: list = []
        router = RouterLLM(
            [primary, secondary], on_fallback=lambda p, e: seen.append((p, e))
        )
        response = await router.complete(_req())
        return primary, secondary, seen, response

    primary, secondary, seen, response = asyncio.run(go())
    assert response.text == "second"
    assert primary.calls == 1 and secondary.calls == 1
    assert [provider for provider, _ in seen] == [primary]


def test_all_failing_providers_raise_the_last_error():
    router = RouterLLM([Boom(ValueError("first")), Boom(ValueError("last"))])

    with pytest.raises(ValueError, match="last"):
        asyncio.run(router.complete(_req()))


def test_retryable_only_does_not_fall_back_on_a_4xx():
    async def go():
        secondary = OK("b")
        router = RouterLLM(
            [Boom(_http_error(400)), secondary], should_fallback=retryable_only
        )
        with pytest.raises(httpx.HTTPStatusError):
            await router.complete(_req())
        return secondary

    assert asyncio.run(go()).calls == 0


def test_retryable_only_falls_back_on_a_5xx():
    router = RouterLLM(
        [Boom(_http_error(503)), OK("recovered")], should_fallback=retryable_only
    )

    assert asyncio.run(router.complete(_req())).text == "recovered"


def test_retryable_only_falls_back_on_a_transport_error():
    router = RouterLLM(
        [Boom(httpx.ConnectError("no route")), OK("backup")],
        should_fallback=retryable_only,
    )

    assert asyncio.run(router.complete(_req())).text == "backup"


def test_empty_providers_is_an_error():
    with pytest.raises(ValueError, match="at least one"):
        RouterLLM([])


def test_stream_uses_the_first_provider():
    async def go():
        router = RouterLLM([OK("first"), OK("second")])
        return [chunk async for chunk in router.stream(_req())]

    assert [chunk.text for chunk in asyncio.run(go())] == ["first"]


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Ask(Step):
    artifact_type = Answer

    async def run(self, call: StepInvocation) -> None:
        response = await call.context.resources.llm.complete(  # type: ignore[union-attr]
            LLMRequest(messages=[Message.user("hi")])
        )
        call.effects.create(Answer(text=response.text))


def test_router_works_inside_a_runtime():
    agent = Group(Group("ask", steps=[Ask()]), on=[Consume(Question)])
    resources = RuntimeResources(
        llm=RouterLLM([Boom(ConnectionError("primary down")), OK("answered")])
    )
    ctx = Context(resources=resources)
    ctx.create(Question(text="q"))

    asyncio.run(Runtime(ctx, groups=[agent]).arun())

    assert isinstance(agent, Group)
    assert ctx.latest(Answer) is not None
    assert ctx.latest(Answer).data.text == "answered"


class StreamBoom(LLMProvider):
    def __init__(self, exc: BaseException, *, fail_after_chunk: bool = False) -> None:
        self.exc = exc
        self.fail_after_chunk = fail_after_chunk
        self.model = "stream-boom"
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise self.exc

    async def stream(self, request: LLMRequest):
        self.calls += 1
        if self.fail_after_chunk:
            yield LLMResponseChunk(text="partial")
        raise self.exc


class StreamOK(LLMProvider):
    def __init__(self, chunks: list[str]) -> None:
        self.chunks = chunks
        self.model = "stream-ok"
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError("complete not expected")

    async def stream(self, request: LLMRequest):
        self.calls += 1
        for text in self.chunks:
            yield LLMResponseChunk(text=text)


def test_stream_falls_back_before_the_first_chunk() -> None:
    async def go():
        primary = StreamBoom(ConnectionError("down"))
        secondary = StreamOK(["a", "b"])
        seen: list = []
        router = RouterLLM(
            [primary, secondary], on_fallback=lambda p, e: seen.append((p, e))
        )
        chunks = [chunk.text async for chunk in router.stream(_req())]
        return primary, secondary, seen, chunks

    primary, secondary, seen, chunks = asyncio.run(go())
    assert chunks == ["a", "b"]
    assert primary.calls == 1 and secondary.calls == 1
    assert [provider for provider, _ in seen] == [primary]


def test_stream_does_not_fall_back_after_yielding_a_chunk() -> None:
    async def go():
        primary = StreamBoom(ConnectionError("mid"), fail_after_chunk=True)
        secondary = StreamOK(["never"])
        router = RouterLLM([primary, secondary])
        received: list[str] = []
        with pytest.raises(ConnectionError, match="mid"):
            async for chunk in router.stream(_req()):
                received.append(chunk.text)
        return primary, secondary, received

    primary, secondary, received = asyncio.run(go())
    assert received == ["partial"]
    assert secondary.calls == 0


def test_stream_respects_should_fallback() -> None:
    async def go():
        primary = StreamBoom(_http_error(400))
        secondary = StreamOK(["never"])
        router = RouterLLM([primary, secondary], should_fallback=retryable_only)
        with pytest.raises(httpx.HTTPStatusError):
            async for _ in router.stream(_req()):
                pass
        return secondary

    assert asyncio.run(go()).calls == 0
