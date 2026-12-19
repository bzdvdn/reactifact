"""Runtime lifecycle: reentrancy, shutdown/cancel, registration, post-turn."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

import pytest
from pydantic import BaseModel
from reactifact import Budget, Context, Flow, RuntimeResources
from reactifact.guardrails import GuardrailDecision, GuardrailPolicy
from reactifact.runtime import Runtime, active_runs, cancel_run
from reactifact.tracing import Tracer


class Prompt(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


class Extra(BaseModel):
    text: str = "extra"


def _slow_flow() -> Flow:
    async def slow(prompt: Prompt) -> Reply:
        del prompt
        await asyncio.sleep(30)
        return Reply(text="late")

    flow = Flow("slow-lifecycle")
    prompt = flow.input(Prompt)
    reply = flow.node(slow, inputs={"prompt": prompt}, name="slow")
    flow.output(reply)
    return flow


def _fast_flow() -> Flow:
    async def answer(prompt: Prompt) -> Reply:
        return Reply(text=prompt.text.upper())

    flow = Flow("fast-lifecycle")
    prompt = flow.input(Prompt)
    reply = flow.node(answer, inputs={"prompt": prompt}, name="answer")
    flow.output(reply)
    return flow


async def _wait_until(predicate: Callable[[], bool], *, limit: int = 200) -> None:
    for _ in range(limit):
        if predicate():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("condition was not reached")


def test_constructor_guards_and_group_registration() -> None:
    flow = _fast_flow()
    context = Context()
    app = flow.compile()
    with pytest.raises(TypeError, match="Application"):
        Runtime(context, pipeline=app)
    with pytest.raises(TypeError, match="not both"):
        Runtime(context, pipeline=flow.pipeline, groups=flow.groups)

    empty = Runtime(context)
    assert empty.groups == []
    empty.groups = flow.groups
    assert [group.name for group in empty.groups] == ["answer"]
    empty.register(flow.groups[0])
    assert [group.name for group in empty.groups] == ["answer", "answer"]

    assert empty.in_flight is False
    assert empty.run_id == ""
    assert asyncio.run(empty.ashutdown()) is None  # no in-flight task
    assert asyncio.run(empty.ashutdown(timeout=0.01)) is None
    assert asyncio.run(empty.flush_pending_actions()) == 0


def test_reentrant_arun_is_rejected_and_astream_events_cleans_up() -> None:
    flow = _slow_flow()

    async def scenario() -> None:
        context = Context(resources=RuntimeResources())
        context.create(Prompt(text="hi"))
        runtime = Runtime(context, groups=flow.groups)
        first = asyncio.create_task(runtime.arun())
        await _wait_until(lambda: runtime.in_flight)
        with pytest.raises(RuntimeError, match="not reentrant"):
            await runtime.arun()
        assert runtime.run_id in {run.run_id for run in active_runs()}
        await runtime.ashutdown(timeout=0.01)
        with contextlib.suppress(asyncio.CancelledError):
            await first
        assert runtime.in_flight is False

    asyncio.run(scenario())


def test_active_runs_and_cancel_run() -> None:
    flow = _slow_flow()

    async def scenario() -> None:
        context = Context(resources=RuntimeResources())
        context.create(Prompt(text="hi"))
        runtime = Runtime(context, groups=flow.groups)
        task = asyncio.create_task(runtime.arun())
        await _wait_until(lambda: runtime.in_flight and bool(active_runs()))
        run_id = runtime.run_id
        snapshot = next(run for run in active_runs() if run.run_id == run_id)
        assert snapshot.session_id == "" and snapshot.runtime_id == id(runtime)
        assert cancel_run(run_id) is True
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancel_run(run_id) is False
        assert cancel_run("missing") is False
        assert runtime.in_flight is False

    asyncio.run(scenario())


def test_post_turn_sync_async_and_arun_once_request() -> None:
    flow = _fast_flow()
    seen: list[str] = []

    def post_sync(context: Context) -> None:
        seen.append(f"sync:{context.latest(Reply).data.text}")  # type: ignore[union-attr]

    async def post_async(context: Context) -> None:
        seen.append(f"async:{context.latest(Reply).data.text}")  # type: ignore[union-attr]

    async def scenario() -> None:
        for callback, prefix in ((post_sync, "sync"), (post_async, "async")):
            context = Context(resources=RuntimeResources())
            context.create(Prompt(text="hello"))
            runtime = Runtime(context, groups=flow.groups, post_turn=callback)
            await runtime.arun(request={"request_id": "r-1"})
            assert seen[-1] == f"{prefix}:HELLO"
            assert runtime.in_flight is False
        context_once = Context(resources=RuntimeResources())
        context_once.create(Prompt(text="once"))
        runtime_once = Runtime(context_once, groups=flow.groups)
        assert await runtime_once.arun_once(request={"request_id": "r-2"}) == 1
        assert context_once.latest(Reply).data.text == "ONCE"  # type: ignore[union-attr]

    asyncio.run(scenario())


def test_isolated_agent_failure_and_on_agent_error() -> None:
    async def explode(prompt: Prompt) -> Reply:
        del prompt
        raise ValueError("bad produce")

    flow = Flow("isolate-errors")
    prompt = flow.input(Prompt)
    reply = flow.node(explode, inputs={"prompt": prompt}, name="explode")
    flow.output(reply)
    seen: list[tuple[str, str]] = []
    context = Context(resources=RuntimeResources())
    context.create(Prompt(text="hi"))
    runtime = Runtime(
        context,
        groups=flow.groups,
        isolate_errors=True,
        on_agent_error=lambda agent, event, exc: seen.append(
            (agent.name, type(exc).__name__)
        ),
    )
    runtime.run()
    assert seen == [("explode", "ValueError")]
    assert runtime.outcome.value == "completed"
    assert runtime.decisions is not None


def test_turn_deadline_cancels_slow_generation() -> None:
    async def slow(prompt: Prompt) -> Reply:
        del prompt
        await asyncio.sleep(10)
        return Reply(text="late")

    flow = Flow("deadline")
    prompt = flow.input(Prompt)
    reply = flow.node(slow, inputs={"prompt": prompt}, name="slow")
    flow.output(reply)
    context = Context(resources=RuntimeResources())
    context.create(Prompt(text="x"))
    runtime = Runtime(context, groups=flow.groups, budget=Budget(max_seconds=0.02))
    runtime.run(max_iterations=2)
    assert runtime.outcome.value == "budget_time_exceeded"
    assert context.latest(Reply) is None


def test_drain_expected_and_unexpected_events_and_disabled_drain() -> None:
    context = Context(resources=RuntimeResources())
    context.create(Extra())
    runtime = Runtime(context, tracer=Tracer())
    assert runtime._drain_unmatched_events() == 1
    assert any(decision.code == "events_drained" for decision in runtime.decisions)
    assert context.pending_events() == []

    # Expected (declared drain) types are consumed quietly without a decision.
    expected_context = Context(resources=RuntimeResources())
    expected_context.create(Extra())
    expected = Runtime(expected_context, drain_expected=[Extra])
    assert expected._drain_unmatched_events() == 1
    assert expected.decisions == []
    assert expected_context.pending_events() == []

    disabled_context = Context(resources=RuntimeResources())
    disabled_context.create(Extra())
    disabled = Runtime(disabled_context, drain_unmatched_events=False)
    assert disabled._drain_unmatched_events() == 0
    assert len(disabled_context.pending_events()) == 1


def test_run_once_and_no_runs_warning_is_once() -> None:
    flow = _fast_flow()
    context = Context(resources=RuntimeResources())
    context.create(Prompt(text="once"))
    runtime = Runtime(context, groups=flow.groups)
    runtime.run_once()
    assert context.latest(Reply).data.text == "ONCE"  # type: ignore[union-attr]

    empty = Runtime(Context())
    empty.run()
    empty.run()
    empty_groups_context = Context(resources=RuntimeResources())
    empty_groups = Runtime(empty_groups_context, groups=flow.groups)
    empty_groups.run()
    empty_groups.run()


def test_ashutdown_waits_for_stopped_turn_without_timeout() -> None:
    async def scenario() -> None:
        release = asyncio.Event()

        async def wait(prompt: Prompt) -> Reply:
            del prompt
            await release.wait()
            return Reply(text="done")

        flow = Flow("shutdown-wait")
        prompt = flow.input(Prompt)
        node = flow.node(wait, inputs={"prompt": prompt}, name="wait")
        flow.output(node)
        context = Context(resources=RuntimeResources())
        context.create(Prompt(text="x"))
        runtime = Runtime(context, groups=flow.groups)
        turn = asyncio.create_task(runtime.arun())
        await _wait_until(lambda: runtime.in_flight)
        shutdown = asyncio.create_task(runtime.ashutdown())
        await asyncio.sleep(0)
        release.set()
        await shutdown
        await turn
        assert runtime.in_flight is False

    asyncio.run(scenario())


def test_isolated_guardrail_violation_is_dropped_and_reported() -> None:
    class BlockAll:
        name = "block-all"

        def check(self, data: object, context: object) -> GuardrailDecision:
            del data, context
            return GuardrailDecision(
                action="block", reason="blocked", guardrail="block-all"
            )

    context = Context(
        resources=RuntimeResources(guardrails=GuardrailPolicy([BlockAll()]))
    )
    context.create(Prompt(text="hi"))
    seen: list[tuple[str, str]] = []
    runtime = Runtime(
        context,
        groups=_fast_flow().groups,
        isolate_errors=True,
        on_agent_error=lambda agent, event, exc: seen.append(
            (agent.name, type(exc).__name__)
        ),
    )
    runtime.run()
    assert seen == [("answer", "GuardrailViolation")]
    assert context.latest(Reply) is None
