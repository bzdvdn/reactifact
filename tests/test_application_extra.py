"""Application properties, lifecycle, streaming and as-tool adapters."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from pydantic import BaseModel
from reactifact import (
    Application,
    Context,
    CurrentRequest,
    Flow,
    RunConfig,
    RuntimeResources,
)
from reactifact.providers import FakeLLM
from reactifact.streaming import ProgressEvent


class Ask(BaseModel):
    text: str


class Ans(BaseModel):
    text: str


def _flow() -> Flow:
    async def answer(ask: Ask, request: CurrentRequest) -> Ans:
        return Ans(text=f"{ask.text}:{request.get('u', '')}")

    flow = Flow("app-extra")
    ask = flow.input(Ask)
    ans = flow.node(answer, inputs={"ask": ask}, name="answer")
    flow.output(ans)
    return flow


def test_application_properties_lifespan_and_close() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[RuntimeResources]:
        events.append("enter")
        resources = RuntimeResources()
        try:
            yield resources
        finally:
            events.append("exit")

    flow = _flow()
    app = flow.compile(config=RunConfig(lifespan=lifespan))
    assert isinstance(app, Application)
    assert app.groups and app.branches == ()
    assert app.seed_types == (Ask,)
    assert app.terminal_types == (Ans,)
    assert app.name == "app-extra"
    with pytest.raises(RuntimeError, match="lifespan"):
        app.run(Ask(text="x"))

    async def scenario() -> Ans:
        async with app as entered:
            assert entered is app
            result = await entered.aanswer(Ask(text="hi"))
            assert isinstance(result, Ans)
            return result

    assert asyncio.run(scenario()).text == "hi:"
    assert events == ["enter", "exit"]

    # Owned trace stores close; borrowed trace stores stay open.
    from reactifact.tracing import TraceStore

    owned = flow.compile(config=RunConfig(traces=True))
    assert owned.trace_store is not None
    owned.close()
    borrowed_store = TraceStore(":memory:")
    borrowed = flow.compile(config=RunConfig(traces=borrowed_store))
    borrowed.close()
    assert asyncio.run(borrowed_store.query())["items"] == []
    borrowed_store.close()


def test_application_streaming_answer_and_tool_adapter() -> None:
    app = _flow().compile()

    async def collect_stream() -> tuple[list[ProgressEvent], Ans]:
        events = [event async for event in app.astream(Ask(text="stream"))]
        assert app.last_result is not None
        result = app.last_result
        assert result.context.latest(Ans).data.text == "stream:"  # type: ignore[union-attr]
        return events, result.context.latest(Ans).data  # type: ignore[union-attr]

    events, ans = asyncio.run(collect_stream())
    assert events and any(event.kind == "run_end" for event in events)
    assert ans.text == "stream:"
    direct = app.answer(Ask(text="sync"))
    assert isinstance(direct, Ans) and direct.text == "sync:"

    tool = app.as_tool(
        name="ask-pipeline",
        description="Ask the pipeline",
        destructive=True,
        timeout=5.0,
    )
    assert tool.name == "ask-pipeline" and tool.destructive is True
    output = asyncio.run(tool.execute({"text": "via tool"}))
    assert output.text == "via tool:"
    assert output.data["text"] == "via tool:"

    # Runtime bound to an explicit context carries request data.
    context = Context(resources=RuntimeResources())
    context.create(Ask(text="ctx"))
    runtime = app.runtime(context)
    runtime.run(request={"u": "bob"})
    assert context.latest(Ans).data.text == "ctx:bob"  # type: ignore[union-attr]

    async def stream_context() -> list[ProgressEvent]:
        ctx = Context(resources=RuntimeResources())
        ctx.create(Ask(text="ctx-stream"))
        return [event async for event in app.astream_context(ctx)]

    ctx_events = asyncio.run(stream_context())
    assert any(event.kind == "run_end" for event in ctx_events)
    assert app.last_result is not None
    assert app.last_result.context.latest(Ans).data.text == "ctx-stream:"  # type: ignore[union-attr]


def test_application_override_and_runtime_guards() -> None:
    app = _flow().compile(config=RunConfig(resources=RuntimeResources(llm=FakeLLM())))
    fake_llm = FakeLLM()
    assert app.override(FakeLLM, fake_llm) is app
    assert app.overrides[FakeLLM] is fake_llm
    assert app.clear_overrides() is app
    assert app.overrides == {}

    with pytest.raises(TypeError, match="supplies its own pipeline"):
        app.runtime(Context(), pipeline=object())
    with pytest.raises(TypeError, match="supplies its own pipeline"):
        app.chat(pipeline=object())

    # Runtime fills app-level llm into context resources when missing.
    ctx = Context(resources=RuntimeResources())
    runtime = app.runtime(ctx)
    assert runtime is not None
    assert ctx.resources.llm is not None

    assert app.mermaid()
    assert app.describe().agents
    assert app.router() is not None
    assert app.http(traces=False, contracts=False) is not None
