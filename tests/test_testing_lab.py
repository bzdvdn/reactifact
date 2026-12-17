"""`reactifact.testing.ScenarioLab`/`Scenario` — the core of `reactifact.testing`
had zero direct pytest coverage (only indirect, via the example scenarios
run through the `reactifact scenario` CLI, which `pytest` never executes). This
module exercises `ScenarioLab.run()`, fault injection + tool restoration,
and multi-turn `Scenario` continuity directly, the way `tests/test_tools.py`
and `tests/test_runtime_errors.py` exercise the primitives they wrap.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel
from reactifact import Consume, Patch, ResourceKey, RuntimeResources, tool
from reactifact._group import Group
from reactifact._step import Step, StepInvocation, step
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.tools.use import ToolAnswer, ToolUse

from tests._scenario_helpers import scenario_lab


def run(coro):
    return asyncio.run(coro)


class Problem(BaseModel):
    text: str


class Report(BaseModel):
    text: str


tool_calls: dict[str, list[dict]] = {}


@tool
async def kubectl(resource: str) -> str:
    """Query the state of k8s resources."""
    tool_calls.setdefault("kubectl", []).append({"resource": resource})
    return f"status {resource}: ok"


class ScriptedLLM(LLMProvider):
    """Answers from a fixed script (see `tests/test_tools.py`)."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text)

    async def stream(self, request: LLMRequest):
        yield LLMResponse(text="")


class UsageLLM(LLMProvider):
    """Like `ScriptedLLM`, but reports token usage (for the scenario report)."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(
            text=text, usage={"prompt_tokens": 10, "completion_tokens": 5}
        )

    async def stream(self, request: LLMRequest):
        yield LLMResponse(text="")


class BuildReport(Step):
    artifact_type = Report

    async def run(self, call: StepInvocation) -> Patch | None:
        a = call.trigger
        if a is None or not isinstance(a.data, ToolAnswer):
            return None
        call.effects.create(Report(text=a.data.text))
        return None


class K8sAgent(Group):
    name = "k8s"
    steps = [
        ToolUse(name="k8s", system="Use the kubectl tool.", tools=[kubectl]),
        BuildReport(),
    ]


def _resources() -> RuntimeResources:
    return RuntimeResources(
        llm=ScriptedLLM(
            [
                '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                '{"type":"answer","text":"pods: all good"}',
            ]
        )
    )


def test_run_happy_path_reports_artifacts_path_llm_and_tools():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )

    result = run(lab.run(Problem(text="check pods")))

    report = result.artifacts(Report).exists()
    assert report.text == "pods: all good"
    result.path.contains("k8s")
    result.llm.max_calls(2)
    result.tools.called("kubectl")
    assert tool_calls["kubectl"] == [{"resource": "pods"}]
    # ToolUse announces its own progress (`context.announce(..., kind="agent")`)
    # — captured without the caller wiring up its own astream() consumer.
    result.events.contains("Deciding next action", kind="agent")
    result.events.min_count(1, kind="agent")


def test_events_not_contains_and_kind_filtering():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )

    result = run(lab.run(Problem(text="check pods")))

    result.events.not_contains("this never happens")
    result.events.not_contains("Deciding next action", kind="status")  # wrong kind
    assert result.events.count(kind="agent") >= 1
    assert result.events.count(kind="nonexistent-kind") == 0
    assert all(
        e.kind == "agent" for e in result.events.all() if "Deciding" in e.message
    )


def test_fresh_context_per_run_does_not_leak_state():
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )

    r1 = run(lab.run(Problem(text="first")))
    r2 = run(lab.run(Problem(text="second")))

    assert r1.context is not r2.context
    r1.artifacts(Report).count(1)
    r2.artifacts(Report).count(1)


def test_fail_injects_a_tool_error_then_recovers_on_retry():
    """The agent's LLM sees a tool-failure message and retries — the
    documented caveat in `reactifact/testing/fault.py`: an injected fault does
    not abort the run, it surfaces to the LLM like a real transient failure.
    """
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=ScriptedLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good after retry"}',
                ]
            )
        ),
    )
    lab.fail("kubectl", ConnectionError("kubectl unreachable"), times=1)

    result = run(lab.run(Problem(text="check pods")))

    calls = result.tools.called("kubectl")
    assert calls[0].error == "kubectl unreachable"
    assert calls[1].error is None
    report = result.artifacts(Report).exists()
    assert report.text == "pods: all good after retry"
    result.errors.none()  # the agent didn't crash, it just saw a tool error


def test_fault_is_one_shot_and_tools_are_restored_after_run():
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )
    tool_use = next(p for p in K8sAgent.steps if isinstance(p, ToolUse))
    original = tool_use.tools["kubectl"]

    lab.fail("kubectl", RuntimeError("boom"))
    run(lab.run(Problem(text="check pods")))
    assert tool_use.tools["kubectl"] is original  # restored, not left wrapped

    # no re-queued fault -> the second run must not fault again
    result = run(lab.run(Problem(text="check pods again")))
    result.errors.none()
    assert result.tools.called("kubectl")[0].error is None


def test_scenario_turn_shares_context_and_aggregates_across_turns():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=ScriptedLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good"}',
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"nodes"}}',
                    '{"type":"answer","text":"nodes: all good"}',
                ]
            )
        ),
    )
    convo = lab.scenario()

    r1 = run(convo.turn(Problem(text="check pods")))
    assert r1.context is convo.context  # same Context reused, not rebuilt

    r2 = run(convo.turn(Problem(text="check nodes")))
    assert r2.context is r1.context

    # both turns' Report artifacts persisted on the one shared context
    r2.artifacts(Report).count(2)
    assert convo.path.times("k8s") >= 2
    convo.tools.called_times("kubectl", 2)
    convo.llm.max_calls(4)
    convo.errors.none()
    convo.events.min_count(2, kind="agent")  # "Deciding next action…" x2 turns


def test_result_report_totals_and_render():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=UsageLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good"}',
                ]
            )
        ),
    )

    result = run(lab.run(Problem(text="check pods")))
    report = result.report

    assert report.turns == 1
    assert report.agents == ["k8s"]
    assert report.tool_calls == 1
    assert report.llm_calls == 2
    assert (report.prompt_tokens, report.completion_tokens) == (20, 10)
    assert report.total_tokens == 30
    assert report.errors == 0
    assert report.outcomes == ["completed"]
    assert report.duration_ms >= 0

    # assertion-surface tokens and the report read the same numbers
    assert result.llm.prompt_tokens == 20
    assert result.llm.completion_tokens == 10
    assert result.llm.tokens == report.total_tokens

    data = report.to_dict()
    assert data["total_tokens"] == 30
    assert data["llm_calls"] == 2
    assert data["agents"] == ["k8s"]

    rendered = report.render()
    assert "scenario report" in rendered
    assert "30 total" in rendered
    assert "completed" in rendered


def test_scenario_report_aggregates_across_turns():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=UsageLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good"}',
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"nodes"}}',
                    '{"type":"answer","text":"nodes: all good"}',
                ]
            )
        ),
    )
    convo = lab.scenario()

    turn1 = run(convo.turn(Problem(text="check pods")))
    assert turn1.report.turns == 1
    assert turn1.report.llm_calls == 2

    run(convo.turn(Problem(text="check nodes")))
    report = convo.report

    assert report.turns == 2
    assert report.llm_calls == 4
    assert report.tool_calls == 2
    assert report.total_tokens == 60
    assert report.agents == ["k8s"]
    assert report.outcomes == ["completed"]


#: A tool list stored typedly (not via `resources.set`), as an app's produce
#: would `resources.require(...)` for its own tool-calling loop.
DECISION_TOOLS: ResourceKey[list] = ResourceKey("decision_tools")


@step(Report)
async def run_dynamic_tools(call: StepInvocation) -> None:
    tools = call.context.resources.require(DECISION_TOOLS)
    try:
        output = await tools[0].execute({"resource": "pods"})
        text = output.text
    except Exception as exc:  # the injected fault surfaces as an error result
        text = f"failed: {exc}"
    call.effects.create(Report(text=text))
    return None


class DynamicToolsAgent(Group):
    name = "dynamic"
    steps = [run_dynamic_tools]


def test_fail_covers_tools_registered_as_typed_resources():
    """`_iter_tool_lists` must scan `_typed`, not just `additional` — otherwise
    `result.tools.called/never_called` silently miss typedly-registered tools."""
    tool_calls.clear()
    resources = RuntimeResources(llm=ScriptedLLM([]))
    resources.register(DECISION_TOOLS, [kubectl])

    lab = scenario_lab(
        [Group(DynamicToolsAgent(), on=[Consume(Problem)])],
        resources=resources,
    )
    lab.fail("kubectl", ConnectionError("typed tool down"), times=1)

    result = run(lab.run(Problem(text="check pods")))

    calls = result.tools.called("kubectl")
    assert calls, "typed tool call was not recorded"
    assert calls[0].error == "typed tool down"
    result.errors.none()
    assert "typed tool down" in result.artifacts(Report).exists().text
    # wrapped in place, then restored on exit
    assert resources.require(DECISION_TOOLS)[0] is kubectl


def test_run_sync_matches_the_async_api():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )

    result = lab.run_sync(Problem(text="check pods"))

    assert result.artifacts(Report).exists().text == "pods: all good"
    result.tools.called("kubectl")


def test_turn_sync_matches_the_async_api():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=ScriptedLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good"}',
                ]
            )
        ),
    )
    convo = lab.scenario()

    result = convo.turn_sync(Problem(text="check pods"))

    assert result.artifacts(Report).exists().text == "pods: all good"
    assert result.context is convo.context


def test_explain_dumps_artifacts_path_tools_and_llm():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )

    text = lab.run_sync(Problem(text="check pods")).explain()

    assert "scenario report" in text
    assert "artifacts:" in text
    assert "Report:" in text
    assert "relations:" in text
    assert "path:" in text and "k8s" in text
    assert "kubectl(" in text
    assert "llm:" in text


def test_scenario_explain_aggregates_across_turns():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=lambda: RuntimeResources(
            llm=ScriptedLLM(
                [
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"pods"}}',
                    '{"type":"answer","text":"pods: all good"}',
                    '{"type":"tool_call","tool":"kubectl","args":{"resource":"nodes"}}',
                    '{"type":"answer","text":"nodes: all good"}',
                ]
            )
        ),
    )
    convo = lab.scenario()
    convo.turn_sync(Problem(text="check pods"))
    convo.turn_sync(Problem(text="check nodes"))

    text = convo.explain()

    assert "turns" in text
    assert "kubectl(" in text


def test_stub_tool_returns_a_canned_output():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )
    lab.stub_tool("kubectl", text="canned status")

    result = lab.run_sync(Problem(text="check pods"))

    call = result.tools.called("kubectl")[0]
    assert call.output is not None and call.output.text == "canned status"
    result.errors.none()
    assert tool_calls.get("kubectl", []) == []  # the real tool never ran


def test_fail_when_narrows_the_fault_to_matching_args():
    tool_calls.clear()
    lab = scenario_lab(
        [Group(K8sAgent(), on=[Consume(Problem), Consume(ToolAnswer)])],
        resources=_resources,
    )
    lab.fail(
        "kubectl",
        ConnectionError("only pods"),
        when=lambda args: args["resource"] == "pods",
    )

    result = lab.run_sync(Problem(text="check pods"))

    assert result.tools.called("kubectl")[0].error == "only pods"


def test_scenario_report_counts_operations():
    from reactifact.testing.lab import _scenario_report
    from reactifact.tracing import AgentSpan, OperationRun, RunTrace

    trace = RunTrace(
        spans=[
            AgentSpan(
                agent="rag",
                operations=[
                    OperationRun(agent="rag", kind="embedding", name="embed"),
                    OperationRun(agent="rag", kind="index", name="search"),
                    OperationRun(agent="rag", kind="retrieval", name="query"),
                ],
            )
        ]
    )

    report = _scenario_report([trace], [])

    assert report.operations == 3
    assert report.embedding_calls == 1
    assert report.index_calls == 1
    assert report.retrieval_calls == 1
    data = report.to_dict()
    assert data["operations"] == 3
    assert data["embedding_calls"] == 1
    assert "knowledge ops" in report.render()


class BoomStep(Step):
    artifact_type = Report

    async def run(self, call: StepInvocation) -> Patch | None:
        raise RuntimeError("boom")


class BoomAgent(Group):
    name = "boom"
    steps = [BoomStep()]


def test_scenario_lab_streams_agent_errors_through_on_event():
    events = []
    lab = scenario_lab(
        [Group(BoomAgent(), on=[Consume(Problem)])],
        resources=RuntimeResources(),
        on_event=events.append,
    )

    result = run(lab.run(Problem(text="check")))

    started = [e for e in events if e.kind == "agent_start"]
    failed = [e for e in events if e.kind == "agent_end" and e.error]
    assert started and started[0].agent == "boom"
    assert failed and "boom" in failed[0].error
    assert any(e.kind == "turn_end" for e in events)
    assert result.errors.count() >= 1


def test_scenario_lab_event_callback_errors_do_not_break_the_run():
    def broken_callback(event):
        raise RuntimeError("reporter is broken")

    lab = scenario_lab(
        [Group(BoomAgent(), on=[Consume(Problem)])],
        resources=RuntimeResources(),
        on_event=broken_callback,
    )

    result = run(lab.run(Problem(text="check")))

    assert result.errors.count() >= 1
