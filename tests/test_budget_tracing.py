"""BudgetLLM exhaustion must still commit and trace the completed generation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel
from reactifact import Budget, Context, Flow, RuntimeResources, tool
from reactifact.budget import RunOutcome
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.recipes import create_tool_agent
from reactifact.runtime import Runtime
from reactifact.tools.use import ToolAnswer
from reactifact.tracing import RunTrace, Tracer, TraceStore


class Prompt(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


class Middle(BaseModel):
    text: str


class Final(BaseModel):
    text: str


class Left(BaseModel):
    text: str


class Right(BaseModel):
    text: str


class UsageLLM(LLMProvider):
    def __init__(self, prompt_tokens: int = 8, completion_tokens: int = 8) -> None:
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        del request
        self.calls += 1
        return LLMResponse(
            text=f"answer-{self.calls}",
            usage={
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
            },
        )

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        del request
        yield LLMResponseChunk(text="")


async def _answer(question: Prompt, llm: LLMProvider) -> Reply:
    response = await llm.complete(LLMRequest(messages=[Message.user(question.text)]))
    return Reply(text=response.text)


def _single_flow() -> Flow:
    flow = Flow("budget-single")
    prompt = flow.input(Prompt)
    reply = flow.node(_answer, inputs={"question": prompt}, name="answer")
    flow.output(reply)
    return flow


async def _single_trace(store: TraceStore) -> tuple[dict[str, Any], RunTrace]:
    page = await store.query()
    items = page["items"]
    assert len(items) == 1
    trace = await store.get(items[0]["id"])
    assert trace is not None
    return items[0], trace


def test_token_budget_commits_generation_and_records_trace_span() -> None:
    async def scenario() -> None:
        store = TraceStore(":memory:")
        context = Context(resources=RuntimeResources(llm=UsageLLM()))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=_single_flow().groups,
            budget=Budget(max_runs=5, max_tokens=10),
            tracer=Tracer(store=store),
        )

        await runtime.arun()

        assert runtime.outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED
        assert runtime.last_stats is not None
        assert runtime.last_stats.runs == 1
        assert runtime.last_stats.total_tokens == 16
        assert context.latest(Reply) is not None
        assert context.latest(Reply).data.text == "answer-1"

        summary, trace = await _single_trace(store)
        assert summary["outcome"] == "budget_tokens_exceeded"
        assert summary["spans"] == 1
        assert summary["llm_calls"] == 1
        assert summary["prompt_tokens"] == 8
        assert summary["completion_tokens"] == 8
        assert len(trace.spans) == 1
        span = trace.spans[0]
        assert span.agent == "answer"
        assert len(span.llm_calls) == 1
        assert span.llm_calls[0].prompt_tokens == 8
        assert span.llm_calls[0].completion_tokens == 8
        assert span.writes and span.writes[0].data_type == "Reply"
        outcome_decision = next(d for d in trace.decisions if d.code == "outcome")
        assert outcome_decision.reason == "budget_tokens_exceeded"
        assert outcome_decision.detail["runs"] == "1"
        assert outcome_decision.detail["total_tokens"] == "16"
        assert outcome_decision.detail["max_tokens"] == "10"

    asyncio.run(scenario())


def test_cost_budget_commits_generation_and_records_span() -> None:
    def pricer(model: str, prompt_tokens: int, completion_tokens: int) -> float:
        del model
        return (prompt_tokens + completion_tokens) * 0.01

    async def scenario() -> None:
        store = TraceStore(":memory:")
        context = Context(resources=RuntimeResources(llm=UsageLLM(), pricer=pricer))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=_single_flow().groups,
            budget=Budget(max_cost=0.1),
            tracer=Tracer(store=store),
        )

        await runtime.arun()

        assert runtime.outcome == RunOutcome.BUDGET_COST_EXCEEDED
        assert runtime.last_stats is not None
        assert runtime.last_stats.runs == 1
        assert abs(runtime.last_stats.cost - 0.16) < 1e-9
        assert context.latest(Reply) is not None

        summary, trace = await _single_trace(store)
        assert summary["outcome"] == "budget_cost_exceeded"
        assert len(trace.spans) == 1
        assert trace.spans[0].agent == "answer"
        assert len(trace.spans[0].llm_calls) == 1

    asyncio.run(scenario())


def test_token_budget_stops_only_the_next_generation() -> None:
    async def first(question: Prompt, llm: LLMProvider) -> Middle:
        response = await llm.complete(
            LLMRequest(messages=[Message.user(question.text)])
        )
        return Middle(text=response.text)

    async def second(middle: Middle) -> Final:
        return Final(text=middle.text + "!")

    flow = Flow("budget-chain")
    prompt = flow.input(Prompt)
    middle = flow.node(first, inputs={"question": prompt}, name="first")
    final = flow.node(second, inputs={"middle": middle}, name="second")
    flow.output(final)

    async def scenario() -> None:
        store = TraceStore(":memory:")
        context = Context(resources=RuntimeResources(llm=UsageLLM()))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=flow.groups,
            budget=Budget(max_tokens=10),
            tracer=Tracer(store=store),
        )

        await runtime.arun(max_iterations=5)

        assert runtime.outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED
        assert runtime.last_stats is not None
        assert runtime.last_stats.runs == 1
        assert context.latest(Middle) is not None
        assert context.latest(Final) is None
        _, trace = await _single_trace(store)
        assert [span.agent for span in trace.spans] == ["first"]

    asyncio.run(scenario())


def test_parallel_generation_crossing_budget_commits_all_completed_spans() -> None:
    async def left(question: Prompt, llm: LLMProvider) -> Left:
        response = await llm.complete(
            LLMRequest(messages=[Message.user(question.text)])
        )
        return Left(text=response.text)

    async def right(question: Prompt, llm: LLMProvider) -> Right:
        response = await llm.complete(
            LLMRequest(messages=[Message.user(question.text)])
        )
        return Right(text=response.text)

    flow = Flow("budget-parallel")
    prompt = flow.input(Prompt)
    left_node = flow.node(left, inputs={"question": prompt}, name="left")
    right_node = flow.node(right, inputs={"question": prompt}, name="right")
    flow.output(left_node)
    flow.output(right_node)

    async def scenario() -> None:
        store = TraceStore(":memory:")
        context = Context(resources=RuntimeResources(llm=UsageLLM()))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=flow.groups,
            budget=Budget(max_tokens=10),
            max_concurrency=2,
            tracer=Tracer(store=store),
        )

        await runtime.arun()

        assert runtime.outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED
        assert runtime.last_stats is not None
        assert runtime.last_stats.runs == 2
        assert context.latest(Left) is not None
        assert context.latest(Right) is not None
        _, trace = await _single_trace(store)
        assert sorted(span.agent for span in trace.spans) == ["left", "right"]

    asyncio.run(scenario())


def test_arun_once_reports_exceeded_outcome_after_commit() -> None:
    async def scenario() -> None:
        context = Context(resources=RuntimeResources(llm=UsageLLM()))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=_single_flow().groups,
            budget=Budget(max_tokens=10),
        )

        runs = await runtime.arun_once()

        assert runs == 1
        assert runtime.outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED
        assert context.latest(Reply) is not None

    asyncio.run(scenario())


def test_tool_loop_agent_crossing_budget_still_traces_and_commits() -> None:
    @tool
    async def echo(text: str) -> str:
        """Echo text."""
        return text

    async def finish(answer: ToolAnswer) -> Reply:
        return Reply(text=answer.text)

    flow = Flow("budget-tool-loop")
    prompt = flow.input(Prompt)
    port = create_tool_agent(
        flow,
        source=prompt,
        output=Reply,
        system="Answer briefly.",
        tools=[echo],
        finish=finish,
        name="assistant",
        max_steps=3,
    )
    flow.output(port)

    class AnswerLLM(UsageLLM):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            del request
            self.calls += 1
            return LLMResponse(
                text='{"type":"answer","text":"done"}',
                usage={
                    "prompt_tokens": self.prompt_tokens,
                    "completion_tokens": self.completion_tokens,
                },
            )

    async def scenario() -> None:
        store = TraceStore(":memory:")
        context = Context(resources=RuntimeResources(llm=AnswerLLM()))
        context.create(Prompt(text="hi"))
        runtime = Runtime(
            context,
            groups=flow.groups,
            budget=Budget(max_tokens=10),
            tracer=Tracer(store=store),
        )

        await runtime.arun()

        assert runtime.outcome == RunOutcome.BUDGET_TOKENS_EXCEEDED
        assert runtime.last_stats is not None
        assert runtime.last_stats.runs == 1
        answer = context.latest(ToolAnswer)
        assert answer is not None and answer.data.text == "done"
        # The finish node (next generation) was stopped by the budget.
        assert context.latest(Reply) is None
        _, trace = await _single_trace(store)
        assert [span.agent for span in trace.spans] == ["assistant:tool"]
        assert len(trace.spans[0].llm_calls) >= 1

    asyncio.run(scenario())
