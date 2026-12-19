"""Typed runtime event streams (`Runtime.astream_events`)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.runtime import Runtime
from reactifact.streaming import (
    AgentEnd,
    AgentStart,
    ArtifactWrite,
    CustomEvent,
    GenerationStart,
    LLMDelta,
    RunEnd,
    RunFailed,
    RunStart,
    Values,
)


class Prompt(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


def _runtime(flow: Flow) -> tuple[Context, Runtime]:
    context = Context(resources=RuntimeResources())
    context.create(Prompt(text="hello"))
    return context, Runtime(context, groups=flow.groups)


def _simple_flow() -> Flow:
    async def answer(prompt: Prompt, context: Context) -> Reply:
        context.announce("working", detail="x")
        return Reply(text=prompt.text.upper())

    flow = Flow("events")
    prompt = flow.input(Prompt)
    reply = flow.node(answer, inputs={"prompt": prompt}, name="answer")
    flow.output(reply)
    return flow


def test_astream_events_collects_typed_modes() -> None:
    flow = _simple_flow()
    _context, runtime = _runtime(flow)

    async def collect() -> list[object]:
        return [
            event
            async for event in runtime.astream_events(
                stream_mode=("custom", "updates", "values", "debug")
            )
        ]

    events = asyncio.run(collect())
    types = {type(event) for event in events}
    assert RunStart in types
    assert GenerationStart in types
    assert AgentStart in types
    assert AgentEnd in types
    assert ArtifactWrite in types
    assert Values in types
    assert CustomEvent in types
    assert RunEnd in types

    run_end = next(event for event in events if isinstance(event, RunEnd))
    assert run_end.outcome == "completed"
    assert run_end.runs == 1
    custom = next(event for event in events if isinstance(event, CustomEvent))
    assert custom.event.message == "working"
    values = [event for event in events if isinstance(event, Values)]
    assert values and values[-1].version == _context.version
    assert any(isinstance(event, RunStart) for event in events)
    assert all(event.run_id for event in events)  # type: ignore[attr-defined]


def test_astream_events_messages_mode_emits_llm_deltas() -> None:
    class StreamLLM(LLMProvider):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(text="done")

        async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
            yield LLMResponseChunk(text="do", finish_reason="stop")

    async def ask(prompt: Prompt, context: Context) -> Reply:
        llm = context.resources.llm
        assert llm is not None
        chunks = [
            chunk.text
            async for chunk in llm.stream(
                LLMRequest(messages=[Message.user(prompt.text)])
            )
        ]
        return Reply(text="".join(chunks))

    flow = Flow("events-messages")
    prompt = flow.input(Prompt)
    reply = flow.node(ask, inputs={"prompt": prompt}, name="ask")
    flow.output(reply)
    context = Context(resources=RuntimeResources(llm=StreamLLM()))
    context.create(Prompt(text="hi"))
    runtime = Runtime(context, groups=flow.groups)

    async def collect() -> list[object]:
        return [event async for event in runtime.astream_events(stream_mode="messages")]

    events = asyncio.run(collect())
    deltas = [event for event in events if isinstance(event, LLMDelta)]
    assert deltas
    assert "".join(delta.delta for delta in deltas) == "do"
    assert any(isinstance(event, RunEnd) for event in events)


def test_astream_events_failure_emits_run_failed_and_reraises() -> None:
    async def explode(prompt: Prompt) -> Reply:
        del prompt
        raise RuntimeError("boom")

    flow = Flow("events-error")
    prompt = flow.input(Prompt)
    reply = flow.node(explode, inputs={"prompt": prompt}, name="explode")
    flow.output(reply)
    _context, runtime = _runtime(flow)

    events: list[object] = []

    async def consume() -> None:
        async for event in runtime.astream_events(stream_mode="debug"):
            events.append(event)

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(consume())
    failed = [event for event in events if isinstance(event, RunFailed)]
    assert len(failed) == 1 and "RuntimeError: boom" in failed[0].error
    # The runtime and its tracer are restored after the failed stream.
    assert runtime.tracer is None


def test_astream_events_rejects_unknown_stream_mode() -> None:
    flow = _simple_flow()
    _context, runtime = _runtime(flow)

    async def consume() -> None:
        async for _ in runtime.astream_events(stream_mode="unknown"):
            pass

    with pytest.raises(ValueError, match="unknown stream_mode"):
        asyncio.run(consume())


def test_astream_events_preserves_existing_composite_tracer() -> None:
    from reactifact.tracing import CompositeTracer, Tracer

    flow = _simple_flow()
    context, runtime = _runtime(flow)
    tracer = CompositeTracer([Tracer()])
    runtime = Runtime(context, groups=flow.groups, tracer=tracer)
    events = asyncio.run(_collect_events(runtime.astream_events(stream_mode="debug")))
    assert any(isinstance(event, RunEnd) for event in events)
    assert runtime.tracer is tracer


async def _collect_events(stream: AsyncIterator[object]) -> list[object]:
    return [event async for event in stream]
