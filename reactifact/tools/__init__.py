"""Tools: contracts, execution logging and LLM tool-use loops."""

from .base import FunctionTool, Tool, tool
from .catalog import (
    DeferredToolGroup,
    ToolCatalog,
    ToolCatalogError,
    ToolFilter,
    ToolSelectionContext,
    ToolSelectionObservation,
    ToolSelector,
)
from .contracts import ToolError, ToolOutput, ToolRun
from .loop import (
    BudgetSource,
    HistoryPolicy,
    OnToolLoopEvent,
    ToolGuard,
    ToolLoop,
    ToolLoopResult,
    ToolLoopStopReason,
    ToolObservation,
)
from .runlog import (
    begin_tool_runs,
    current_produce_name,
    end_tool_runs,
    execute_tool,
    reset_current_produce,
    set_current_produce,
    tool_runs,
)

__all__ = [
    "BudgetSource",
    "DeferredToolGroup",
    "FunctionTool",
    "Tool",
    "ToolCatalog",
    "ToolCatalogError",
    "ToolFilter",
    "ToolSelectionContext",
    "ToolSelectionObservation",
    "ToolSelector",
    "HistoryPolicy",
    "OnToolLoopEvent",
    "ToolError",
    "ToolGuard",
    "ToolLoop",
    "ToolLoopResult",
    "ToolLoopStopReason",
    "ToolObservation",
    "ToolOutput",
    "ToolRun",
    "begin_tool_runs",
    "current_produce_name",
    "end_tool_runs",
    "execute_tool",
    "reset_current_produce",
    "set_current_produce",
    "tool",
    "tool_runs",
]
