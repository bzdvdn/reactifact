"""Declarative tool policy for loops (allow / deny / require approval)."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from ..context import Context
from .base import Tool
from .native import ToolCall

PolicyAction = Literal["allow", "deny", "approve"]


@dataclass(frozen=True)
class ToolPolicyDecision:
    """Result of evaluating a tool call against a policy."""

    action: PolicyAction
    reason: str = ""
    code: str = ""
    policy: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == "allow"


@runtime_checkable
class ToolPolicy(Protocol):
    """Structural policy: return a decision (or awaitable decision) per call."""

    def evaluate(
        self,
        tool: Tool,
        call: ToolCall,
        context: Context | None = None,
    ) -> ToolPolicyDecision | Awaitable[ToolPolicyDecision]: ...


class DefaultToolPolicy:
    """Metadata-driven default policy.

    - `destructive=True` or `requires_approval=True` -> `"approve"`
      (`APPROVAL_REQUIRED`): blocking `ToolLoop` reports it as blocked with a
      clear reason, while `ToolUseHITL(tool_policy=...)` /
      `create_tool_agent(..., hitl=True, tool_policy=...)` turns it into a
      `PendingQuestion(kind="approve")`.
    - Authz denial when a `RuntimeResources.authorizer` is configured ->
      `"deny"` (`FORBIDDEN`).
    - Everything else -> `"allow"`.

    Pass `allow_destructive=True` to let destructive tools run (for loops with
    their own approval handling), or `require_approval_for_mutating=True` to
    also ask for `mutating=True` tools.
    """

    def __init__(
        self,
        *,
        allow_destructive: bool = False,
        require_approval_for_mutating: bool = False,
        respect_authz: bool = True,
    ) -> None:
        self.allow_destructive = allow_destructive
        self.require_approval_for_mutating = require_approval_for_mutating
        self.respect_authz = respect_authz

    def evaluate(
        self,
        tool: Tool,
        call: ToolCall,
        context: Context | None = None,
    ) -> ToolPolicyDecision:
        del call
        if (
            self.respect_authz
            and context is not None
            and not context.resources.authorize("execute", tool.name)
        ):
            return ToolPolicyDecision(
                "deny",
                reason=f"principal is not allowed to execute tool '{tool.name}'",
                code="FORBIDDEN",
                policy="default",
            )
        needs_approval = (
            (tool.destructive or tool.requires_approval) and not self.allow_destructive
        ) or (self.require_approval_for_mutating and tool.mutating)
        if needs_approval:
            return ToolPolicyDecision(
                "approve",
                reason=f"tool '{tool.name}' requires approval",
                code="APPROVAL_REQUIRED",
                policy="default",
            )
        return ToolPolicyDecision("allow", reason="", code="ALLOWED", policy="default")


async def evaluate_tool_policy(
    policy: ToolPolicy,
    tool: Tool,
    call: ToolCall,
    context: Context | None = None,
) -> ToolPolicyDecision:
    """Awaits the policy if it is async and normalizes its decision."""
    decision = policy.evaluate(tool, call, context)
    if inspect.isawaitable(decision):
        decision = await decision
    if not isinstance(decision, ToolPolicyDecision):
        raise TypeError(
            "ToolPolicy.evaluate must return ToolPolicyDecision, "
            f"got {type(decision).__name__}"
        )
    return decision


def policy_guard(
    policy: ToolPolicy,
    *,
    context: Context | None = None,
) -> Callable[[Tool, ToolCall], Awaitable[str | None]]:
    """Adapts a `ToolPolicy` to a `ToolLoop.guard_tool`-shaped async hook."""

    async def guard(tool: Tool, call: ToolCall) -> str | None:
        decision = await evaluate_tool_policy(policy, tool, call, context)
        if decision.allowed:
            return None
        label = decision.code or decision.action
        detail = decision.reason or f"tool '{tool.name}' blocked by policy ({label})"
        return f"{label}: {detail}"

    return guard


__all__ = [
    "DefaultToolPolicy",
    "PolicyAction",
    "ToolPolicy",
    "ToolPolicyDecision",
    "evaluate_tool_policy",
    "policy_guard",
]
