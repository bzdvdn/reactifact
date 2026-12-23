"""Declarative tool policy (allow / deny / approve) on ToolLoop."""

from __future__ import annotations

import asyncio
from typing import Any

from reactifact import Context, RuntimeResources, tool
from reactifact.authz import PermissionPolicy, Principal
from reactifact.decisions import reset_decision_sink, set_decision_sink
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
)
from reactifact.tools import (
    DefaultToolPolicy,
    ToolLoop,
    ToolPolicyDecision,
    policy_guard,
)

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
