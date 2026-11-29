"""Agents: the reaction unit and the steps they run.

`Agent` owns work and policy; `Binding` owns the `Consume` wiring.
`Step` is the work unit inside it; `@agent` is the one-function shortcut.
"""

from ..read import Read
from .agent import Agent, AgentSource
from .binding import Binding
from .decorator import agent
from .step import (
    Drop,
    Edit,
    Emit,
    Ensure,
    Guard,
    GuardResult,
    Latest,
    Relate,
    Scope,
    Step,
    StepInvocation,
    Unscoped,
    When,
)

__all__ = [
    "Agent",
    "Binding",
    "AgentSource",
    "Drop",
    "Edit",
    "Emit",
    "Ensure",
    "Guard",
    "GuardResult",
    "Latest",
    "Read",
    "Relate",
    "Scope",
    "Step",
    "StepInvocation",
    "Unscoped",
    "When",
    "agent",
]
