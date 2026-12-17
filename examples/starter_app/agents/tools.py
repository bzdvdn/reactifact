"""`tools` mode: a ToolUse node group mounted in a normal Flow."""

from __future__ import annotations

from reactifact._group import ToolUseGroup
from reactifact.flow.legacy import Flow
from reactifact.tools.use import ToolAnswer

from ..models import Question
from ..tools import add

TOOLS_GROUP = ToolUseGroup(
    system="Use the add tool whenever arithmetic is needed.",
    tools=[add],
    name="assistant",
)
TOOLS_FLOW = Flow(name="starter-tools")
_TOOL_GROUPS = TOOLS_FLOW.include(TOOLS_GROUP, name="starter-tools", on=Question)
_TOOL_NODE = _TOOL_GROUPS[0].nodes[0]
TOOLS_FLOW.start(_TOOL_NODE, seed=Question).finish(_TOOL_NODE, answer=ToolAnswer)

__all__ = ["TOOLS_FLOW", "TOOLS_GROUP"]
