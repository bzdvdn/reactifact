"""Declarative tool policy (allow / deny / approve) on ToolLoop."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Context, Flow, RuntimeResources, tool
from reactifact.authz import PermissionPolicy, Principal
from reactifact.decisions import reset_decision_sink, set_decision_sink
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)
from reactifact.recipes import create_tool_agent
from reactifact.tools import (
    DefaultToolPolicy,
    ToolLoop,
    ToolPolicyDecision,
    policy_guard,
)
from reactifact.tools.use import Observation, ToolAnswer

CALLS: list[str] = []


@tool
async def read_file(path: str) -> str:
    """Read a file."""
    CALLS.append(f"read:{path}")
    return f"contents:{path}"


@tool(destructive=True)
async def delete_file(path: str) -> str:
    """Delete a file."""
    CALLS.append(f"delete:{path}")
    return f"deleted:{path}"


class ScriptedLLM(LLMProvider):
    def __init__(self, bodies: list[dict[str, Any]]) -> None:
        self.bodies = list(bodies)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        body = (
            self.bodies.pop(0)
            if self.bodies
            else {"choices": [{"message": {"content": "done"}}]}
        )
        message = (body.get("choices") or [{}])[0].get("message", {})
        return LLMResponse(text=message.get("content") or "", raw=body)

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


def _call(call_id: str, name: str, args: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": args},
                        }
                    ],
                }
            }
        ]
    }


def _answer(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}}]}


def _run_policy_loop(
    tool: Any,
    *,
    policy: Any,
    resources: RuntimeResources | None = None,
) -> tuple[Any, list[Any]]:
    CALLS.clear()
    decisions: list[Any] = []
    llm = ScriptedLLM([_call("1", tool.name, '{"path": "a"}'), _answer("done")])
    res = resources or RuntimeResources(llm=llm)
    res.llm = llm
    ctx = Context(resources=res)
    token = set_decision_sink(decisions.append)
    try:
        result = asyncio.run(
            ToolLoop(
                system="s",
                user="u",
                tools=[tool],
                tool_policy=policy,
            ).run(ctx)
        )
    finally:
        reset_decision_sink(token)
    return result, decisions


def test_default_policy_blocks_approval_required_tool_and_audits() -> None:
    result, decisions = _run_policy_loop(delete_file, policy=DefaultToolPolicy())
    assert CALLS == []
    assert result.text == "done"
    obs = result.observations[0]
    assert obs.error.startswith("APPROVAL_REQUIRED:")
    assert obs.error_info is not None and obs.error_info.code == "TOOL_BLOCKED"
    policy_decisions = [d for d in decisions if d.code == "tool_policy"]
    assert len(policy_decisions) == 1
    assert policy_decisions[0].reason == "APPROVAL_REQUIRED"
    assert policy_decisions[0].detail["action"] == "approve"
    assert policy_decisions[0].detail["tool"] == "delete_file"


def test_default_policy_can_allow_destructive_and_allows_regular() -> None:
    result, decisions = _run_policy_loop(
        delete_file, policy=DefaultToolPolicy(allow_destructive=True)
    )
    assert CALLS == ["delete:a"]
    assert result.observations[0].error == ""
    assert [d.detail["action"] for d in decisions if d.code == "tool_policy"] == [
        "allow"
    ]

    result, _ = _run_policy_loop(read_file, policy=DefaultToolPolicy())
    assert CALLS == ["read:a"]
    assert result.observations[0].error == ""


def test_default_policy_respects_authz() -> None:
    resources = RuntimeResources(
        principal=Principal(id="alice", capabilities=("viewer",)),
        authorizer=PermissionPolicy(grants={"viewer": {"run:*"}}),
    )
    result, decisions = _run_policy_loop(
        read_file, policy=DefaultToolPolicy(), resources=resources
    )
    assert CALLS == []
    assert result.observations[0].error.startswith("FORBIDDEN:")
    assert any(
        d.code == "tool_policy" and d.detail["action"] == "deny" for d in decisions
    )


def test_custom_async_policy_and_policy_guard_adapter() -> None:
    class DenyPolicy:
        async def evaluate(self, tool: Any, call: Any, context: Any = None) -> Any:
            return ToolPolicyDecision(
                "deny",
                reason=f"blocked {tool.name}/{call.args.get('path')}",
                code="CUSTOM_DENY",
            )

    result, decisions = _run_policy_loop(read_file, policy=DenyPolicy())
    assert CALLS == []
    assert result.observations[0].error == "CUSTOM_DENY: blocked read_file/a"
    assert any(
        d.code == "tool_policy" and d.detail["code"] == "CUSTOM_DENY" for d in decisions
    )

    from reactifact.tools.native import ToolCall

    async def check_guard_toolcall() -> str | None:
        guard = policy_guard(DenyPolicy())
        return await guard(
            read_file, ToolCall(id="1", name="read_file", args={"path": "a"})
        )

    assert asyncio.run(check_guard_toolcall()) == "CUSTOM_DENY: blocked read_file/a"


@tool(requires_approval=True)
async def publish_file(path: str) -> str:
    """Publish a file."""
    CALLS.append(f"publish:{path}")
    return f"published:{path}"


class Ask(BaseModel):
    text: str


class Reply(BaseModel):
    text: str


async def _finish(answer: ToolAnswer) -> Reply:
    return Reply(text=answer.text)


def _json_message(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": text}}]}


def _hitl_app(
    llm: LLMProvider,
    *,
    tools: list[Any],
    policy: Any,
    max_approvals: int | None = None,
    traces: bool = False,
) -> Any:
    flow = Flow("policy-hitl")
    source = flow.input(Ask)
    port = create_tool_agent(
        flow,
        name="assistant",
        source=source,
        output=Reply,
        system="Use tools when needed.",
        tools=tools,
        finish=_finish,
        hitl=True,
        tool_policy=policy,
        max_approvals=max_approvals,
    )
    flow.output(port)
    return flow.compile(
        resources=RuntimeResources(llm=llm),
        traces=traces,
        validate=False,
    )


def test_hitl_policy_approval_bridges_question_resume_and_trace() -> None:
    CALLS.clear()
    llm = ScriptedLLM(
        [
            _json_message(
                '{"type":"tool_call","tool":"delete_file","args":{"path":"a"}}'
            ),
            _json_message('{"type":"answer","text":"done"}'),
        ]
    )
    app = _hitl_app(llm, tools=[delete_file], policy=DefaultToolPolicy(), traces=True)
    result = app.run(Ask(text="go"))

    assert CALLS == []
    questions = result.context.pending_questions()
    assert len(questions) == 1
    question = questions[0].data
    assert question.kind == "approve"
    assert question.notes["tool_id"] == "delete_file"
    assert question.notes["policy"] == "default"
    assert question.notes["policy_action"] == "approve"
    assert question.notes["policy_code"] == "APPROVAL_REQUIRED"
    assert question.notes["policy_reason"] == "tool 'delete_file' requires approval"
    assert "requires approval" in question.question

    trace = asyncio.run(result.trace())
    assert trace is not None
    decisions = [d for d in trace.decisions if d.code == "tool_policy"]
    assert len(decisions) == 1
    assert decisions[0].agent == "assistant"
    assert decisions[0].reason == "APPROVAL_REQUIRED"
    assert decisions[0].detail["tool"] == "delete_file"
    assert decisions[0].detail["action"] == "approve"
    assert decisions[0].detail["code"] == "APPROVAL_REQUIRED"
    assert decisions[0].detail["policy"] == "default"

    result.context.resume(questions[0].id, "yes")
    resumed = app.run_context(result.context)
    assert resumed.latest(Reply).data.text == "done"
    assert CALLS == ["delete:a"]
    observations = [
        artifact.data.text for artifact in resumed.context.list_artifacts(Observation)
    ]
    assert "deleted:a" in observations


def test_hitl_policy_requires_approval_metadata_becomes_question() -> None:
    CALLS.clear()
    llm = ScriptedLLM(
        [
            _json_message(
                '{"type":"tool_call","tool":"publish_file","args":{"path":"a"}}'
            ),
            _json_message('{"type":"answer","text":"done"}'),
        ]
    )
    app = _hitl_app(llm, tools=[publish_file], policy=DefaultToolPolicy())
    result = app.run(Ask(text="go"))

    assert CALLS == []
    questions = result.context.pending_questions()
    assert len(questions) == 1
    assert questions[0].data.kind == "approve"
    assert questions[0].data.notes["policy_code"] == "APPROVAL_REQUIRED"
    result.context.resume(questions[0].id, "yes")
    resumed = app.run_context(result.context)
    assert resumed.latest(Reply).data.text == "done"
    assert CALLS == ["publish:a"]


def test_hitl_policy_allow_runs_destructive_and_deny_blocks() -> None:
    CALLS.clear()
    allowed = ScriptedLLM(
        [
            _json_message(
                '{"type":"tool_call","tool":"delete_file","args":{"path":"a"}}'
            ),
            _json_message('{"type":"answer","text":"done"}'),
        ]
    )
    app = _hitl_app(
        allowed,
        tools=[delete_file],
        policy=DefaultToolPolicy(allow_destructive=True),
        traces=True,
    )
    result = app.run(Ask(text="go"))
    assert result.context.pending_questions() == []
    assert result.latest(Reply).data.text == "done"
    assert CALLS == ["delete:a"]
    trace = asyncio.run(result.trace())
    assert trace is not None
    decisions = [d for d in trace.decisions if d.code == "tool_policy"]
    assert [d.detail["action"] for d in decisions] == ["allow"]

    class DenyPolicy:
        async def evaluate(
            self, tool: Any, call: Any, context: Any = None
        ) -> ToolPolicyDecision:
            return ToolPolicyDecision(
                "deny",
                reason=f"blocked {tool.name}/{call.args.get('path')}",
                code="CUSTOM_DENY",
                policy="custom",
            )

    CALLS.clear()
    denied = ScriptedLLM(
        [
            _json_message(
                '{"type":"tool_call","tool":"read_file","args":{"path":"a"}}'
            ),
            _json_message('{"type":"answer","text":"skipped"}'),
        ]
    )
    app_deny = _hitl_app(denied, tools=[read_file], policy=DenyPolicy(), traces=True)
    result_deny = app_deny.run(Ask(text="go"))
    assert result_deny.context.pending_questions() == []
    assert result_deny.latest(Reply).data.text == "skipped"
    assert CALLS == []
    observations = [
        artifact.data.text
        for artifact in result_deny.context.list_artifacts(Observation)
    ]
    assert observations == ["CUSTOM_DENY: blocked read_file/a"]
    trace = asyncio.run(result_deny.trace())
    assert trace is not None
    decisions = [d for d in trace.decisions if d.code == "tool_policy"]
    assert len(decisions) == 1
    assert decisions[0].detail["action"] == "deny"
    assert decisions[0].detail["code"] == "CUSTOM_DENY"


def test_hitl_policy_approve_for_non_destructive_respects_denial() -> None:
    CALLS.clear()

    class ApproveReads:
        def evaluate(
            self, tool: Any, call: Any, context: Any = None
        ) -> ToolPolicyDecision:
            return ToolPolicyDecision(
                "approve",
                reason="review before reading",
                code="REVIEW_READ",
                policy="custom",
            )

    llm = ScriptedLLM(
        [
            _json_message(
                '{"type":"tool_call","tool":"read_file","args":{"path":"a"}}'
            ),
            _json_message('{"type":"answer","text":"ok"}'),
        ]
    )
    app = _hitl_app(llm, tools=[read_file], policy=ApproveReads())
    result = app.run(Ask(text="go"))

    assert CALLS == []
    question = result.context.pending_questions()[0].data
    assert question.kind == "approve"
    assert "tool 'read_file'" in question.question
    assert "review before reading" in question.question
    assert question.notes["policy_code"] == "REVIEW_READ"
    result.context.resume(result.context.pending_questions()[0].id, "no")
    resumed = app.run_context(result.context)
    assert resumed.latest(Reply).data.text == "ok"
    assert CALLS == []
    observations = [
        artifact.data.text for artifact in resumed.context.list_artifacts(Observation)
    ]
    assert "Tool 'read_file' call was not approved by the user." in observations


def test_create_tool_agent_tool_policy_requires_hitl() -> None:
    flow = Flow("blocking")
    source = flow.input(Ask)
    with pytest.raises(TypeError, match="tool_policy require hitl=True"):
        create_tool_agent(
            flow,
            name="assistant",
            source=source,
            output=Reply,
            tools=[read_file],
            finish=_finish,
            hitl=False,
            tool_policy=DefaultToolPolicy(),
        )
