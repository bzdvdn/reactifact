"""`tools` mode: a ToolUseGroup bundled into a normal Pipeline."""

from __future__ import annotations

from reactifact import Pipeline
from reactifact.consume import Consume
from reactifact.group import ToolUseGroup
from reactifact.tools.use import ToolAnswer

from ..models import Question
from ..tools import add

TOOLS_GROUP = ToolUseGroup(
    system="Use the add tool whenever arithmetic is needed.",
    tools=[add],
    name="assistant",
).pipeline_groups(name="starter-tools", consumes=[Consume(Question)])[0]

TOOLS_PIPELINE = Pipeline(
    seed_type=Question,
    answer_type=ToolAnswer,
    name="starter-tools",
)
TOOLS_PIPELINE.mount([TOOLS_GROUP])

__all__ = ["TOOLS_GROUP", "TOOLS_PIPELINE"]
