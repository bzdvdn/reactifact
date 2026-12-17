"""`tools` mode: a reusable HITL-capable tool loop mounted on a Flow."""

from __future__ import annotations

from reactifact import Flow
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer

from ..models import Question
from ..tools import add

flow = Flow(name="starter-tools")
_question = flow.input(Question)
_answer = create_tool_agent(
    flow,
    name="assistant",
    source=_question,
    output=ToolAnswer,
    system="Use the add tool whenever arithmetic is needed.",
    tools=[add],
)
flow.output(_answer)

#: The starter tools flow (compatibility name used by the app).
TOOLS_FLOW = flow

__all__ = ["TOOLS_FLOW", "flow"]
