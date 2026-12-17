"""Concurrent runtimes sharing one RuntimeResources keep per-turn state isolated."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from pydantic import BaseModel
from reactifact import Budget, Consume, Context, Patch, RuntimeResources
from reactifact._group import Group
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.quota import Quota, QuotaTracker
from reactifact.runtime import Runtime
from reactifact.tracing import RunTrace, Tracer


class Query(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class SlowProvider(LLMProvider):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.calls.append(request.messages[-1].content)
        try:
            await asyncio.sleep(0.03)
            return LLMResponse(
                text="ok:" + request.messages[-1].content,
                usage={"prompt_tokens": 3, "completion_tokens": 2},
            )
        finally:
            self.in_flight -= 1

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        response = await self.complete(request)
        yield LLMResponseChunk(text=response.text, finish_reason="stop")


class Ask(Group):
    async def run(self, event, context):
        query = context.get(event.artifact_id)
        if query is None:
            return None
        response = await context.resources.llm.complete(
            LLMRequest(messages=[Message.user(query.data.text)])
        )
        return Patch().create(Answer(text=response.text))


class CapturingTracer(Tracer):
    def __init__(self) -> None:
        super().__init__()
        self.traces: list[RunTrace] = []

    async def on_turn_end(self, trace: RunTrace) -> None:
        self.traces.append(trace)


def test_concurrent_runtimes_sharing_resources_do_not_clobber_turn_state() -> None:
    provider = SlowProvider()
    quota = QuotaTracker(Quota(max_tokens=100))
    resources = RuntimeResources(llm=provider, quota=quota)

    tracer1 = CapturingTracer()
    tracer2 = CapturingTracer()

    async def scenario() -> tuple[Runtime, Runtime, Context, Context]:
        ctx1 = Context(resources=resources)
        ctx2 = Context(resources=resources)
        ctx1.create(Query(text="one"), id="query:1")
        ctx2.create(Query(text="two"), id="query:2")
        runtime1 = Runtime(
            ctx1,
            groups=[Group(Ask(), on=[Consume(Query)])],
            budget=Budget(max_tokens=100),
            tracer=tracer1,
        )
        runtime2 = Runtime(
            ctx2,
            groups=[Group(Ask(), on=[Consume(Query)])],
            budget=Budget(max_tokens=100),
            tracer=tracer2,
        )
        await asyncio.gather(runtime1.arun(), runtime2.arun())
        return runtime1, runtime2, ctx1, ctx2

    runtime1, runtime2, ctx1, ctx2 = asyncio.run(scenario())

    assert [a.data.text for a in ctx1.list_artifacts(Answer)] == ["ok:one"]
    assert [a.data.text for a in ctx2.list_artifacts(Answer)] == ["ok:two"]
    assert provider.calls == ["one", "two"]
    assert provider.max_in_flight == 2

    # Per-turn budget trackers and spans stay on each turn's copy.
    assert runtime1.last_stats is not None
    assert runtime2.last_stats is not None
    assert runtime1.last_stats.prompt_tokens == 3
    assert runtime1.last_stats.completion_tokens == 2
    assert runtime2.last_stats.prompt_tokens == 3
    assert runtime2.last_stats.completion_tokens == 2
    assert len(tracer1.traces) == 1
    assert len(tracer2.traces) == 1
    assert [span.agent for span in tracer1.traces[0].spans] == ["Ask"]
    assert [span.agent for span in tracer2.traces[0].spans] == ["Ask"]

    # Shared quota accumulates both turns; shared resources stay unwrapped.
    assert quota.usage("default").tokens == 10
    assert quota.usage("default").calls == 2
    assert resources.llm is provider
    assert resources.budget is None
    assert resources.budget_tracker is None
    assert resources.run_id == ""
    assert ctx1.resources is resources
    assert ctx2.resources is resources
