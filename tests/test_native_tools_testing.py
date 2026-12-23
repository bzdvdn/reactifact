"""Native tool-loop agents and `reactifact.testing` scenario harness."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import (
    ArtifactKey,
    Budget,
    Context,
    CurrentRequest,
    Flow,
    PendingQuestion,
    RunConfig,
    RuntimeResources,
    current_request,
    tool,
)
from reactifact.chat import Chat
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)
from reactifact.recipes import create_tool_agent
from reactifact.testing import (
    AssertionFailure,
    ScenarioError,
    ScenarioLab,
    ScenarioSkip,
    assert_golden,
    assert_golden_file,
    capture,
    mode_from_env,
    prompt_hashes,
)
from reactifact.testing import (
    TestChat as ChatClient,
)
from reactifact.testing import (
    TestPipeline as PipelineClient,
)
from reactifact.testing.events import (
    ScenarioEvent,
    current_event_sink,
    reset_event_sink,
    set_event_sink,
)
from reactifact.testing.golden import GOLDEN_UPDATE_ENV_VAR, GoldenRun
from reactifact.testing.mock import (
    ResourceFault,
    ResourceFaultInstaller,
    _FailingProxy,
)
from reactifact.testing.runtime import arun_agents, run_agents
from reactifact.tools import FinalAnswer, ToolError, ToolOutput
from reactifact.tools.agent import AgentAsTool, _agent_name, _as_groups
from reactifact.tools.use import (
    DeferredToolGroup,
    NativeToolUse,
    Observation,
    ToolAnswer,
    ToolUse,
    ToolUseHITL,
)


class Ask(BaseModel):
    text: str
    query_id: str = ""


class Reply(BaseModel):
    text: str


class RequestAsked(BaseModel):
    text: str


class RequestAnswered(BaseModel):
    text: str


async def _answer_request(
    question: RequestAsked, request: CurrentRequest
) -> RequestAnswered:
    return RequestAnswered(text=f"{question.text}:{request.get('user', 'anon')}")


class UsageLLM(LLMProvider):
    def __init__(self, responses: list[str], usage: dict | None = None) -> None:
        self.responses = list(responses)
        self.requests: list[LLMRequest] = []
        self.usage = usage or {"prompt_tokens": 10, "completion_tokens": 5}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        text = self.responses.pop(0) if self.responses else "{}"
        return LLMResponse(text=text, usage=self.usage)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


class NativeLLM(LLMProvider):
    def __init__(self, bodies: list[dict]) -> None:
        self.bodies = list(bodies)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        body = self.bodies.pop(0) if self.bodies else {"choices": []}
        message = (body.get("choices") or [{}])[0].get("message", {})
        return LLMResponse(text=message.get("content", "") or "", raw=body)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


class MixedLLM(LLMProvider):
    def __init__(self, items: list[dict | str]) -> None:
        self.items = list(items)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        item = self.items.pop(0)
        if isinstance(item, str):
            return LLMResponse(text=item)
        message = (item.get("choices") or [{}])[0].get("message", {})
        return LLMResponse(text=message.get("content", "") or "", raw=item)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


def _tool_call(name: str, args: dict) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "1",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args),
                            },
                        }
                    ],
                }
            }
        ]
    }


def _native_answer(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


CALLS: list[dict] = []


@tool
async def lookup(query: str) -> str:
    """Look up a fact."""
    CALLS.append({"tool": "lookup", "query": query})
    return f"fact:{query}"


@tool
async def flaky(query: str) -> str:
    """Fail on demand."""
    CALLS.append({"tool": "flaky", "query": query})
    raise RuntimeError("boom")


@tool(destructive=True)
async def delete_pod(name: str) -> str:
    """Delete a pod."""
    CALLS.append({"tool": "delete_pod", "name": name})
    return f"deleted:{name}"


@tool
async def lazy_native_tool(query: str) -> str:
    """Lazy tool loaded through DeferredToolGroup in native mode."""
    CALLS.append({"tool": "lazy_native_tool", "query": query})
    return f"lazy:{query}"


@tool
async def long_error_tool() -> ToolOutput:
    """Return a long error that must obey the observation cap."""
    return ToolOutput.failed(ToolError(code="E_LONG", message="E" * 100))


@tool
async def error_info_tool() -> str:
    """Return a typed ToolError only."""
    raise ValueError("hidden")


class ErrorInfoOnly:
    name = "broken"
    description = "broken"
    destructive = False
    schema: dict = {}

    async def execute(self, args):
        return ToolOutput.failed(
            ToolError(code="E_BROKEN", message="bad input", retryable=True)
        )


async def _finish(answer: ToolAnswer) -> Reply:
    return Reply(text=answer.text)


def _agent_flow(
    *,
    tools=(lookup,),
    hitl: bool = False,
    name: str = "assistant",
    finish=_finish,
    **kwargs,
):
    flow = Flow("agent")
    source = flow.input(Ask)
    port = create_tool_agent(
        flow,
        name=name,
        source=source,
        output=Reply,
        system="Use tools when needed.",
        tools=list(tools),
        finish=finish,
        hitl=hitl,
        **kwargs,
    )
    flow.output(port)
    return flow


def _run_flow(flow: Flow, llm: LLMProvider, seed: Ask | None = None, **resources):
    res = RuntimeResources(llm=llm, **resources)
    return flow.run(seed or Ask(text="check"), resources=res)


def test_create_tool_agent_blocking_modes_events_hooks_and_answer_ids():
    CALLS.clear()
    events: list[tuple[str, dict]] = []
    flow = _agent_flow(
        max_steps=2,
        mode="json",
        answer_id="fixed:answer",
        on_event=lambda name, payload: events.append((name, payload)),
    )
    res = _run_flow(
        flow,
        UsageLLM(
            [
                '{"type":"tool_call","tool":"lookup","args":{"query":"pods"}}',
                '{"type":"answer","text":"pods are fine"}',
            ]
        ),
        Ask(text="check", query_id="q1"),
    )
    assert res.latest(Reply).data.text == "pods are fine"
    answer = res.latest(ToolAnswer)
    assert answer is not None and answer.id == "fixed:answer"
    assert CALLS == [{"tool": "lookup", "query": "pods"}]
    assert [name for name, _ in events] == [
        "round_start",
        "tool_call",
        "tool_result",
        "round_start",
        "final",
    ]

    # native and auto fallback
    native_flow = _agent_flow(mode="native")
    native = _run_flow(
        native_flow,
        NativeLLM(
            [_tool_call("lookup", {"query": "x"}), _native_answer("native done")]
        ),
    )
    assert native.latest(Reply).data.text == "native done"

    auto_flow = _agent_flow(
        mode="auto",
        native_answer_ok=lambda text: False,
    )
    auto = _run_flow(
        auto_flow,
        MixedLLM(
            [_native_answer("not usable"), '{"type":"answer","text":"json done"}']
        ),
    )
    assert auto.latest(Reply).data.text == "json done"

    with pytest.raises(TypeError, match="hitl=False"):
        _agent_flow(hitl=True, mode="native")
    with pytest.raises(TypeError, match="require hitl=True"):
        _agent_flow(hitl=False, max_asks=1)

    key = ArtifactKey(ToolAnswer, prefix="ans", field="query_id")
    key_flow = _agent_flow(
        name="keyed",
        answer_id=key,
        query_id_of=lambda artifact: artifact.data.query_id,
    )
    keyed = _run_flow(
        key_flow,
        UsageLLM(['{"type":"answer","text":"ok"}']),
        Ask(text="x", query_id="qid"),
    )
    assert keyed.latest(ToolAnswer).id == "ans:qid"

    def answer_id_of(trigger, query_id):
        return f"custom:{query_id}"

    flow2 = _agent_flow(
        name="custom-id",
        answer_id_of=answer_id_of,
        query_id_of=lambda artifact: artifact.data.query_id,
    )
    custom = _run_flow(
        flow2,
        UsageLLM(['{"type":"answer","text":"ok"}']),
        Ask(text="x", query_id="qid2"),
    )
    assert custom.latest(ToolAnswer).id == "custom:qid2"

    with pytest.raises(TypeError, match="not both"):
        ToolUse("s", [], answer_id="a", answer_id_of=answer_id_of)
    with pytest.raises(TypeError, match="ArtifactKey\\[ToolAnswer\\]"):
        ToolUse("s", [], answer_id=ArtifactKey(Reply, prefix="r"))

    with pytest.raises(TypeError, match="needs finish"):
        _agent_flow_toolanswer_bad()


def _agent_flow_toolanswer_bad():
    flow = Flow("badfinish")
    src = flow.input(Ask)
    create_tool_agent(
        flow,
        name="bad",
        source=src,
        output=Reply,
        finish=None,
        system="s",
    )


def test_create_tool_agent_failures_budget_forced_answer_and_hooks():
    CALLS.clear()
    # unknown tool, tool exception, missing tool, forced answer
    flow = _agent_flow(max_steps=2)
    llm = UsageLLM(
        [
            '{"type":"tool_call","tool":"missing","args":{}}',
            '{"type":"tool_call","tool":"flaky","args":{"query":"q"}}',
            '{"type":"answer","text":"forced"}',
        ]
    )
    res = _run_flow(flow, llm)
    assert res.latest(Reply).data.text == "forced"

    # no decision -> honest text
    flow_no = _agent_flow(max_steps=1)
    no_res = _run_flow(flow_no, UsageLLM(["not json", '{"text":"forced"}']))
    assert no_res.latest(Reply).data.text == "Could not reach a decision."

    # tool not specified / answer branches
    flow_tool = _agent_flow(max_steps=2)
    tool_res = _run_flow(
        flow_tool,
        UsageLLM(['{"type":"tool_call","tool":"","args":{}}', "{}"]),
    )
    assert tool_res.latest(Reply)

    # max_tool_calls budget
    flow_budget = _agent_flow(max_steps=2)
    budget_llm = UsageLLM(
        [
            '{"type":"tool_call","tool":"lookup","args":{"query":"a"}}',
            '{"type":"answer","text":"budgeted"}',
        ]
    )
    buried = RuntimeResources(llm=budget_llm, budget=Budget(max_tool_calls=0))
    res_budget = flow_budget.run(Ask(text="x"), resources=buried)
    assert res_budget.latest(Reply).data.text == "budgeted"

    # query_id / goal / redactor hooks
    seen: list[tuple[str, str]] = []

    def goal(ctx, trigger, query_id):
        seen.append((trigger.id if trigger else "", query_id))
        return "custom goal"

    class Mask:
        def redact(self, text: str) -> str:
            return text.replace("secret", "***")

    flow_hooks = _agent_flow(
        max_steps=1,
        query_id_of=lambda art: art.data.query_id,
        goal_of=goal,
    )
    hooks_res = _run_flow(
        flow_hooks,
        UsageLLM(['{"type":"answer","text":"secret answer"}']),
        Ask(text="x", query_id="qq"),
        redactor=Mask(),
    )
    assert seen and seen[0][1] == "qq"
    assert hooks_res.latest(Reply).data.text == "secret answer"

    # error_info-only tool path and _run_tool direct
    ctx = Context(resources=RuntimeResources())
    engine = ToolUse("s", [lookup])
    out = asyncio.run(engine._run_tool({}, "missing", {}, context=ctx))
    assert "Unknown tool" in out
    out2 = asyncio.run(
        engine._run_tool({"broken": ErrorInfoOnly()}, "broken", {}, context=ctx)
    )
    assert "E_BROKEN" in out2 and "retryable" in out2
    # destructive tools are refused in blocking mode
    out4 = asyncio.run(
        engine._run_tool(
            {"delete_pod": delete_pod}, "delete_pod", {"name": "p"}, context=ctx
        )
    )
    assert "destructive" in out4
    out5 = asyncio.run(
        engine._run_tool(
            {"lookup": lookup},
            "lookup",
            {"query": "q"},
            context=ctx,
            allow_destructive=True,
        )
    )
    assert out5 == "fact:q"


def test_deferred_tool_groups_sync_and_async_loaders_and_unknown():
    extra_group = DeferredToolGroup(
        group_id="g1",
        display_name="Group 1",
        description="extra",
        tool_names=["lookup"],
        loader=lambda: [lookup],
    )

    async def async_loader():
        return [lookup]

    async_group = DeferredToolGroup(
        group_id="g2",
        display_name="Group 2",
        description="async extra",
        tool_names=["lookup", "missing"],
        loader=async_loader,
    )
    engine = ToolUse("s", [], deferred_tool_groups=[extra_group, async_group])
    loaded: dict[str, dict] = {}
    unknown = asyncio.run(engine._load_tool_group(loaded, {"group_id": "nope"}))
    assert "Unknown tool group" in unknown
    msg = asyncio.run(engine._load_tool_group(loaded, {"group_id": "g1"}))
    assert "Loaded" in msg and "lookup" in loaded["g1"]
    msg2 = asyncio.run(
        engine._load_tool_group(loaded, {"group_id": "g2", "tool_names": ["lookup"]})
    )
    assert "lookup" in msg2
    block = engine._deferred_groups_block({"g1": loaded["g1"]})
    assert "Tool groups available on demand" in block
    assert engine._deferred_groups_block({"g1": {}, "g2": {}}) == ""
    prompt = engine._system_prompt()
    assert "Tool groups available on demand" in prompt

    flow = _agent_flow(tools=[], max_steps=3, deferred_tool_groups=[extra_group])
    res = _run_flow(
        flow,
        UsageLLM(
            [
                '{"type":"tool_call","tool":"load_tools","args":{"group_id":"g1"}}',
                '{"type":"tool_call","tool":"lookup","args":{"query":"z"}}',
                '{"type":"answer","text":"loaded"}',
            ]
        ),
    )
    assert res.latest(Reply).data.text == "loaded"

    native = ToolUse("s", [], mode="native", deferred_tool_groups=[extra_group])
    assert native.deferred_tool_groups == [extra_group]
    with pytest.raises(ValueError, match="mode"):
        ToolUse("s", [], mode="bad")  # type: ignore[arg-type]
    assert NativeToolUse("s", []).mode == "native"
    assert isinstance(engine._available_tools(loaded), dict)


def test_hitl_flow_ask_resume_approval_deny_and_caps():
    CALLS.clear()
    # clarification ask/resume
    flow = _agent_flow(hitl=True, max_asks=1, tools=[lookup])
    llm = UsageLLM(
        [
            '{"type":"ask","text":"which?"}',
            '{"type":"answer","text":"done"}',
        ]
    )
    app = flow.compile(resources=RuntimeResources(llm=llm), validate=False)
    result = app.run(Ask(text="x"))
    questions = result.context.pending_questions()
    assert questions and questions[0].data.kind == "clarify"
    result.context.resume(questions[0].id, "one")
    result2 = app.run_context(result.context)
    assert result2.latest(Reply).data.text == "done"
    assert result2.context.list_artifacts(Observation)

    # destructive approval approved
    CALLS.clear()
    flow_del = _agent_flow(hitl=True, tools=[delete_pod])
    llm_del = UsageLLM(
        [
            '{"type":"tool_call","tool":"delete_pod","args":{"name":"pod-1"}}',
            '{"type":"answer","text":"deleted ok"}',
        ]
    )
    app_del = flow_del.compile(resources=RuntimeResources(llm=llm_del), validate=False)
    r = app_del.run(Ask(text="clean"))
    q = r.context.pending_questions()[0]
    assert q.data.kind == "approve" and q.data.notes["tool_id"] == "delete_pod"
    r.context.resume(q.id, {"approved": True})
    r2 = app_del.run_context(r.context)
    assert r2.latest(Reply).data.text == "deleted ok"
    assert CALLS and CALLS[0]["name"] == "pod-1"

    # denied approval
    CALLS.clear()
    llm_deny = UsageLLM(
        [
            '{"type":"tool_call","tool":"delete_pod","args":{"name":"pod-2"}}',
            '{"type":"answer","text":"not deleted"}',
        ]
    )
    app_deny = flow_del.compile(
        resources=RuntimeResources(llm=llm_deny), validate=False
    )
    r = app_deny.run(Ask(text="clean"))
    q = r.context.pending_questions()[0]
    r.context.resume(q.id, "no")
    r2 = app_deny.run_context(r.context)
    assert r2.latest(Reply).data.text == "not deleted"
    assert not CALLS

    # direct HITL helpers for duplicate question / max_asks / missing text / no tool
    ctx = Context(resources=RuntimeResources())
    effects = __import__("reactifact").Effects(ctx)
    hitl = ToolUseHITL("ask", [lookup], max_asks=1, max_approvals=1)
    hitl._handle_ask(ctx, effects, "q", [], "")
    assert any(
        isinstance(getattr(op, "data", None), ToolAnswer)
        and op.data.text == "Question not specified."
        for op in effects.operations
    )
    effects2 = __import__("reactifact").Effects(ctx)
    hitl._handle_ask(ctx, effects2, "q", [], "What?")
    assert any(
        op.data.question == "What?"
        for op in effects2.operations
        if isinstance(getattr(op, "data", None), PendingQuestion)
    )
    ctx2 = Context()
    q2 = ctx2.create(
        PendingQuestion(question="What?", kind="clarify", notes={"query_id": "q"})
    )
    ctx2.resume(q2.id, "yes")
    effects3 = __import__("reactifact").Effects(ctx2)
    hitl._handle_ask(ctx2, effects3, "q", [], "What?")
    assert any(
        "already asked" in op.data.text
        for op in effects3.operations
        if isinstance(getattr(op, "data", None), Observation)
    )

    # destructive duplicate/denied/cap branches
    ctx3 = Context()
    effects4 = __import__("reactifact").Effects(ctx3)
    decision = SimpleNamespace(tool="delete_pod", args={"name": "x"}, type="tool_call")
    hitl2 = ToolUseHITL("ask", [delete_pod], max_approvals=0)
    assert hitl2._handle_destructive(ctx3, effects4, "q", [], decision) is True
    assert any(
        "Approval limit" in op.data.text
        for op in effects4.operations
        if isinstance(getattr(op, "data", None), Observation)
    )

    # _resolve branches
    ctx4 = Context()
    obs = ctx4.create(Observation(query_id="q", text="x"))
    event = SimpleNamespace(artifact_id=obs.id)
    resolved = hitl._resolve(ctx4, event)
    assert resolved is not None and resolved.kind == "continue"
    question = ctx4.create(PendingQuestion(question="?", notes={"query_id": "q"}))
    assert hitl._resolve(ctx4, SimpleNamespace(artifact_id=question.id)) is None
    ctx4.resume(question.id, "answer")
    resumed = hitl._resolve(ctx4, SimpleNamespace(artifact_id=question.id))
    assert resumed is not None and resumed.kind == "resume"
    assert hitl._history(ctx4, "q") == [obs.data]


def test_agent_as_tool_native_flow_pending_and_empty():
    async def sub(question: Ask) -> Reply:
        return Reply(text="echo:" + question.text)

    def factory():
        flow = Flow("sub")
        q = flow.input(Ask)
        out = flow.node(sub, inputs={"question": q}, name="sub")
        flow.output(out)
        return flow

    delegate = AgentAsTool(
        name="ask_specialist",
        description="Delegate.",
        agent_factory=factory,
        resources=RuntimeResources(),
        input_type=Ask,
        output_type=Reply,
    )
    output = asyncio.run(delegate.execute({"query": "hi"}))
    assert output.ok and output.text == "echo:hi"

    # pending question in sub-agent
    async def asker(question: Ask) -> PendingQuestion:
        return PendingQuestion(question="clarity?", notes={"query_id": "q"})

    def pending_factory():
        flow = Flow("pending")
        q = flow.input(Ask)
        out = flow.node(asker, inputs={"question": q}, name="asker")
        flow.output(out)
        return flow

    pending_delegate = AgentAsTool(
        name="ask",
        description="d",
        agent_factory=pending_factory,
        resources=RuntimeResources(),
        input_type=Ask,
        output_type=Reply,
    )
    out = asyncio.run(pending_delegate.execute({"query": "hi"}))
    assert out.error and "needs clarification" in out.error

    # no output
    async def silent(question: Ask) -> Reply:
        return Reply(text="")

    assert _as_groups([]) == []
    assert isinstance(_as_groups(factory()), list)
    assert _agent_name([]) == "sub-agent"
    assert _agent_name([SimpleNamespace(name="x")]) == "x"
    assert _agent_name([object(), object()]) == "object"


def test_scenario_lab_faults_resources_assertions_events_and_report(tmp_path):
    CALLS.clear()
    flow = _agent_flow()
    app = flow.compile(
        resources=RuntimeResources(
            llm=UsageLLM(
                [
                    '{"type":"tool_call","tool":"lookup","args":{"query":"a"}}',
                    '{"type":"answer","text":"done"}',
                ]
            )
        )
    )
    events: list[ScenarioEvent] = []
    lab = ScenarioLab(app, on_event=events.append)
    lab.fail("lookup", RuntimeError("boom"), times=1)
    lab.stub_tool("lookup", text="stubbed", times=1)
    result = asyncio.run(lab.run(Ask(text="check")))
    assert result.artifacts(Reply).exists().text == "done"
    assert result.artifacts(Reply).matches("done").text == "done"
    assert result.artifacts(Reply).contains("do").text == "done"
    result.artifacts(Reply).field_equals("text", "done")
    result.artifacts(Reply).equals(text="done")
    result.artifacts(Reply).field_in("text", ["done", "x"])
    result.artifacts(Reply).count(1)
    result.artifacts(Reply).latest()
    result.artifacts(PendingQuestion).none()
    result.artifacts(Reply).all()
    result.tools.called_any("lookup")
    result.tools.called_times("lookup", 1)
    result.tools.called_with("lookup", query="a")
    result.tools.never_called("other")
    assert result.tools.call_order() == ["lookup"]
    result.path.contains("assistant:tool")
    assert result.path.times("assistant:tool") >= 1
    result.path.sequence("assistant:tool", "assistant:finish")
    result.path.exact_sequence(*result.path.all())
    result.path.any_of("assistant:tool")
    result.path.not_contains("nope")
    assert result.llm.calls >= 1
    result.events.contains("Deciding next action")
    assert result.operations.all() is not None
    result.relations.none(relation="missing")
    result.errors.none()
    assert result.context_hash
    assert "scenario report" in result.report.render()
    assert result.report.to_dict()["turns"] == 1
    assert "artifacts:" in result.explain()
    assert events and any(e.kind == "turn_end" for e in events)

    for assertion in [
        lambda: result.artifacts(Reply).matches("nope"),
        lambda: result.artifacts(Reply).field_equals("text", "x"),
        lambda: result.artifacts(Reply).equals(text="x"),
        lambda: result.artifacts(Reply).contains("zzz"),
        lambda: result.artifacts(Reply).field_in("text", ["x"]),
        lambda: result.artifacts(Reply).count(2),
        lambda: result.artifacts(PendingQuestion).exists(),
        lambda: result.artifacts(Reply).none(),
        lambda: result.tools.called("missing"),
        lambda: result.tools.called_times("lookup", 2),
        lambda: result.tools.called_with("lookup", query="x"),
        lambda: result.tools.called_any("nope"),
        lambda: result.tools.never_called("lookup"),
        lambda: result.path.contains("nope"),
        lambda: result.path.not_contains("assistant:tool"),
        lambda: result.path.sequence("assistant:finish", "assistant:tool"),
        lambda: result.path.exact_sequence("nope"),
        lambda: result.path.any_of("nope"),
        lambda: result.relations.has(relation="nope"),
    ]:
        with pytest.raises(AssertionFailure):
            assertion()  # type: ignore[operator]

    # bad assertions on empty context
    empty = Context()
    from reactifact.testing.assertions import ArtifactAssertions

    with pytest.raises(AssertionFailure):
        ArtifactAssertions(empty, Reply).exists()
    with pytest.raises(AssertionFailure):
        ArtifactAssertions(empty, Reply).linked("x")

    # stub_resource returns a value, fail_resource errors and restores
    class R:
        def __init__(self):
            self.calls = 0

        def value(self, x=0):
            self.calls += 1
            return x

        async def avalue(self, x=0):
            self.calls += 1
            return x

        async def agen(self, x=0):
            yield x

    r = R()
    proxy = _FailingProxy(r, ResourceFault("r", returns="stub"))
    assert proxy.value(1) == "stub"
    assert r.calls == 0
    proxy2 = _FailingProxy(r, ResourceFault("r", side_effect=["a", RuntimeError("b")]))
    assert proxy2.value(1) == "a"
    with pytest.raises(RuntimeError):
        proxy2.value(2)
    proxy3 = _FailingProxy(r, ResourceFault("r", error=ValueError("fail"), times=1))
    with pytest.raises(ValueError):
        proxy3.value(1)
    assert proxy3.value(2) == 2
    proxy4 = _FailingProxy(
        r, ResourceFault("r", error=ValueError("fail"), method="avalue")
    )
    assert proxy4.value(3) == 3
    with pytest.raises(ValueError):
        asyncio.run(proxy4.avalue(1))
    proxy5 = _FailingProxy(r, ResourceFault("r", returns="x"))
    assert proxy5.value.__name__ == "_failing_sync"

    async def drain(p):
        return [x async for x in p.agen(1)]

    proxy6 = _FailingProxy(
        r, ResourceFault("r", side_effect=[1], when=lambda a, k: True, delay=0)
    )
    assert asyncio.run(drain(proxy6)) == [1]
    proxy7 = _FailingProxy(
        r, ResourceFault("r", error=RuntimeError("x"), when=lambda a, k: False)
    )
    assert asyncio.run(drain(proxy7)) == [1]

    resources = RuntimeResources(llm=UsageLLM([]))
    with (
        ResourceFaultInstaller(
            resources,
            [ResourceFault("llm", error=RuntimeError("bad"), method="complete")],
        ),
        pytest.raises(RuntimeError),
    ):
        asyncio.run(resources.llm.complete(LLMRequest(messages=[])))
    assert isinstance(resources.llm, UsageLLM)
    with (
        pytest.raises(ScenarioError, match="no such resource"),
        ResourceFaultInstaller(
            resources, [ResourceFault("nope", error=RuntimeError())]
        ),
    ):
        pass
    empty_res = RuntimeResources()
    with (
        pytest.raises(ScenarioError, match="is None"),
        ResourceFaultInstaller(empty_res, [ResourceFault("llm", error=RuntimeError())]),
    ):
        pass

    # ScenarioLab stub_resource path and scenario multi-turn
    flow_s = _agent_flow(hitl=False)
    app2 = flow_s.compile(resources=_FakeResourceResources())
    lab2 = ScenarioLab(app2)
    lab2.stub_resource("custom", returns="ok")
    lab2.fail_resource("custom", RuntimeError("bad"), times=1)
    res2 = asyncio.run(lab2.run(Ask(text="x")))
    assert res2.context
    sc = lab2.scenario()
    sc.turn_sync(Ask(text="one"))
    sc.turn_sync(Ask(text="two"))
    assert sc.path.all()
    assert "artifacts:" in sc.explain()
    assert sc.report.turns == 2
    sc.assert_golden(tmp_path / "sc.json")
    assert sc.relations.all() is not None
    res_sync = ScenarioLab(app2).run_sync(Ask(text="x"))
    assert res_sync.context

    # event sink helpers
    def sink(event):
        return None

    token = set_event_sink(sink)
    assert current_event_sink() is sink
    reset_event_sink(token)
    assert current_event_sink() is None
    assert ScenarioEvent("agent_start", agent="a").render() == "→ agent a"
    assert ScenarioEvent("turn_start").render() == "turn started"


class _CustomResource:
    def __init__(self):
        self.value = 1


def _FakeResourceResources():
    res = RuntimeResources(
        llm=UsageLLM(['{"type":"answer","text":"ok"}', '{"type":"answer","text":"ok"}'])
    )
    res.set("custom", _CustomResource())
    return res


def test_golden_snapshots_errors_and_test_clients(tmp_path):
    ctx = Context()
    ctx.create(Reply(text="x"))
    golden = capture(ctx)
    assert golden.context_sha256
    path = tmp_path / "g.json"
    golden.save(path)
    assert GoldenRun.load(path) == golden
    assert assert_golden(ctx, golden) is None
    assert_golden_file(ctx, path)
    update_path = tmp_path / "update.json"
    assert_golden_file(ctx, update_path)
    ctx2 = Context()
    ctx2.create(Reply(text="y"))
    with pytest.raises(AssertionFailure, match="drifted"):
        assert_golden(ctx2, golden)
    assert_golden_file(ctx2, update_path, update=True)
    assert_golden(ctx2, GoldenRun.load(update_path))
    with pytest.raises(AssertionFailure, match="no trace"):
        assert_golden(
            ctx, GoldenRun(context_sha256=golden.context_sha256, prompt_hashes=("p",))
        )
    trace = SimpleNamespace(spans=[])
    assert prompt_hashes(trace) == []  # type: ignore[arg-type]
    with pytest.raises(AssertionFailure, match="prompt hashes drifted"):
        assert_golden(
            ctx,
            GoldenRun(context_sha256=golden.context_sha256, prompt_hashes=("p",)),
            trace=trace,  # type: ignore[arg-type]
        )
    import os

    os.environ[GOLDEN_UPDATE_ENV_VAR] = "1"
    try:
        assert_golden_file(ctx, update_path)
    finally:
        os.environ.pop(GOLDEN_UPDATE_ENV_VAR, None)

    # TestPipeline / TestChat
    flow = _agent_flow()
    app = flow.compile(
        resources=RuntimeResources(llm=UsageLLM(['{"type":"answer","text":"ok"}']))
    )
    with PipelineClient(app) as client:
        assert client.run(Ask(text="x")).latest(Reply)
        assert client.answer(Ask(text="x"))
        assert asyncio.run(client.arun(Ask(text="x")))
        assert asyncio.run(client.aanswer(Ask(text="x")))
        assert client.last_result is not None and client.last_context is not None
        client.override(LLMProvider, UsageLLM(['{"type":"answer","text":"ok"}']))
    client.close()

    # Build a minimal chat Flow whose answer is Reply
    async def answer_msg(ask: Ask) -> Reply:
        return Reply(text="reply:" + ask.text)

    chat_flow2 = Flow("chat")
    q = chat_flow2.input(Ask)
    ans = chat_flow2.node(answer_msg, inputs={"ask": q}, name="answer")
    chat_flow2.output(ans)
    chat = Chat(
        pipeline=chat_flow2,
        config=RunConfig(resources=_FakeResourceResources()),
        validate=False,
    )
    with ChatClient(chat) as tchat:
        assert asyncio.run(tchat.invoke("hi"))["reply"] == "reply:hi"
        assert asyncio.run(tchat.answer("again")).text == "reply:again"
        events = asyncio.run(_collect(tchat.stream("third")))
        assert events
        assert asyncio.run(tchat.history())["messages"]
        tchat.override(LLMProvider, UsageLLM([]))
    tchat.close()
    with PipelineClient(flow) as tp:
        assert tp.answer(Ask(text="x"))


async def _collect(agen):
    return [item async for item in agen]


def test_testing_runtime_helpers_and_pytest_plugin_hooks(monkeypatch):
    from reactifact.testing import pytest_plugin

    flow = _agent_flow()
    ctx = Context(
        resources=RuntimeResources(llm=UsageLLM(['{"type":"answer","text":"ok"}']))
    )
    ctx.create(Ask(text="x"))
    rt = run_agents(ctx, flow.groups)
    assert rt.last_stats is not None

    ctx2 = Context(
        resources=RuntimeResources(llm=UsageLLM(['{"type":"answer","text":"ok"}']))
    )
    ctx2.create(Ask(text="x"))
    rt2 = asyncio.run(arun_agents(ctx2, flow.groups))
    assert rt2.last_stats is not None

    async def scenario_coro():
        pass

    async def skip_coro():
        raise ScenarioSkip("skip me")

    assert (
        pytest_plugin.pytest_pyfunc_call(
            SimpleNamespace(obj=scenario_coro, funcargs={})
        )
        is True
    )

    async def sync_coro():
        pass

    assert (
        pytest_plugin.pytest_pyfunc_call(SimpleNamespace(obj=lambda: None, funcargs={}))
        is None
    )

    skipped: list[str] = []
    monkeypatch.setattr(pytest, "skip", lambda reason="": skipped.append(reason))
    assert (
        pytest_plugin.pytest_pyfunc_call(SimpleNamespace(obj=skip_coro, funcargs={}))
        is True
    )
    assert skipped == ["skip me"]

    factory = (
        pytest_plugin.scenario_lab.__wrapped__()
        if hasattr(pytest_plugin.scenario_lab, "__wrapped__")
        else None
    )
    if factory is not None:
        lab = factory(
            flow.compile(
                resources=RuntimeResources(
                    llm=UsageLLM(['{"type":"answer","text":"ok"}'])
                )
            )
        )
        assert isinstance(lab, ScenarioLab)
    assert mode_from_env() in {"live", "record", "replay"}


def test_scenario_lab_and_scenario_forward_turn_request() -> None:
    flow = Flow("request-scenario")
    q = flow.input(RequestAsked)
    out = flow.node(_answer_request, inputs={"question": q}, name="answer")
    flow.output(out)

    lab = ScenarioLab(flow.compile())
    result = lab.run_sync(RequestAsked(text="hi"), request={"user": "alice"})
    assert result.context.latest(RequestAnswered).data.text == "hi:alice"  # type: ignore[union-attr]
    assert dict(current_request()) == {}

    sync_scenario = lab.scenario()
    sync_turn = sync_scenario.turn_sync(
        RequestAsked(text="sync"), request={"user": "dave"}
    )
    assert sync_turn.context.latest(RequestAnswered).data.text == "sync:dave"  # type: ignore[union-attr]
    assert dict(current_request()) == {}

    async def _scenario() -> None:
        async_res = await lab.run(RequestAsked(text="yo"), request={"user": "bob"})
        assert async_res.context.latest(RequestAnswered).data.text == "yo:bob"  # type: ignore[union-attr]
        scenario = lab.scenario()
        turn1 = await scenario.turn(RequestAsked(text="one"), request={"user": "carol"})
        assert turn1.context.latest(RequestAnswered).data.text == "one:carol"  # type: ignore[union-attr]
        assert dict(current_request()) == {}

    asyncio.run(_scenario())


@tool(max_observation_chars=5)
async def compact_json_tool(query: str) -> ToolOutput:
    """Return a compact model text with a per-tool cap."""
    return ToolOutput(
        data={"full": "x" * 100},
        llm_text=f"compact-{query}",
    )


@tool(internal=True)
async def internal_json_tool(query: str) -> str:
    """Internal executor hidden from blocking/HITL JSON loops."""
    CALLS.append({"tool": "internal_json_tool", "query": query})
    return "internal"


def test_json_loops_use_model_text_cap_and_hide_internal_tools():
    CALLS.clear()
    ctx = Context(resources=RuntimeResources())
    engine = ToolUse("s", [compact_json_tool, internal_json_tool])
    out = asyncio.run(
        engine._run_tool(
            {"compact_json_tool": compact_json_tool},
            "compact_json_tool",
            {"query": "q"},
            context=ctx,
        )
    )
    assert out.startswith("compa")
    assert "truncated" in out
    hidden = asyncio.run(
        engine._run_tool(
            {"internal_json_tool": internal_json_tool},
            "internal_json_tool",
            {"query": "q"},
            context=ctx,
        )
    )
    assert "internal" in hidden
    assert CALLS == []
    available = engine._available_tools({})
    assert "compact_json_tool" in available
    assert "internal_json_tool" not in available
    prompt = engine._system_prompt()
    assert "compact_json_tool" in prompt
    assert "internal_json_tool" not in prompt

    hitl = ToolUseHITL("s", [compact_json_tool, internal_json_tool])
    assert "internal_json_tool" not in hitl._system_prompt()
    assert "internal_json_tool" not in hitl._visible_tools()

    # Error branches also obey the loop/tool cap.
    error_engine = ToolUse("s", [long_error_tool], max_observation_chars=12)
    error_text = asyncio.run(
        error_engine._run_tool(
            {"long_error_tool": long_error_tool},
            "long_error_tool",
            {},
            context=Context(resources=RuntimeResources()),
        )
    )
    assert "truncated" in error_text
    # HITL accepts the loop-level cap and create_tool_agent forwards it.
    hitl_capped = ToolUseHITL("s", [compact_json_tool], max_observation_chars=4)
    assert hitl_capped.max_observation_chars == 4
    capped = asyncio.run(
        hitl_capped._run_tool(
            {"compact_json_tool": compact_json_tool},
            "compact_json_tool",
            {"query": "q"},
            context=Context(resources=RuntimeResources()),
        )
    )
    assert capped.startswith("comp")
    assert "truncated" in capped
    hitl_flow = _agent_flow(hitl=True, max_observation_chars=40)
    assert hitl_flow is not None


def test_native_tool_use_supports_deferred_tool_groups():
    CALLS.clear()
    group = DeferredToolGroup(
        group_id="native-g1",
        display_name="Native group",
        description="lazy native",
        tool_names=["lazy_native_tool"],
        loader=lambda: [lazy_native_tool],
    )

    class CapturingNative(LLMProvider):
        def __init__(self, bodies: list[dict]) -> None:
            self.bodies = list(bodies)
            self.tools_seen: list[list[str]] = []

        async def complete(self, request: LLMRequest) -> LLMResponse:
            self.tools_seen.append(
                [
                    item["function"]["name"]
                    for item in request.extra.get("tools", [])
                    if isinstance(item, dict)
                ]
            )
            body = self.bodies.pop(0)
            message = (body.get("choices") or [{}])[0].get("message", {})
            return LLMResponse(
                text=message.get("content", "") or "",
                raw=body,
            )

        async def stream(self, request: LLMRequest):
            yield LLMResponseChunk(text="")

    llm = CapturingNative(
        [
            _tool_call("load_tools", {"group_id": "native-g1"}),
            _tool_call("lazy_native_tool", {"query": "x"}),
            _native_answer("native loaded"),
        ]
    )
    flow = _agent_flow(
        tools=[],
        mode="native",
        max_steps=4,
        deferred_tool_groups=[group],
    )
    res = _run_flow(flow, llm)
    assert res.latest(Reply).data.text == "native loaded"
    assert CALLS == [{"tool": "lazy_native_tool", "query": "x"}]
    assert "load_tools" in llm.tools_seen[0]
    assert "lazy_native_tool" not in llm.tools_seen[0]
    assert "lazy_native_tool" in llm.tools_seen[1]


def test_create_tool_agent_forwards_typed_native_events() -> None:
    typed: list[Any] = []

    flow = _agent_flow(mode="native", on_typed_event=typed.append)
    res = _run_flow(
        flow,
        NativeLLM([_tool_call("lookup", {"query": "x"}), _native_answer("done")]),
    )
    assert res.latest(Reply).data.text == "done"
    assert typed[0].kind == "round_start"
    assert isinstance(typed[-1], FinalAnswer)
    assert typed[-1].text == "done"

    with pytest.raises(TypeError, match="hitl=False"):
        _agent_flow(hitl=True, on_typed_event=typed.append)
