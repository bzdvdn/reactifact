"""The canonical native/DSML tool-calling loop engine."""

from .compaction import (
    SummarizeHistory,
    TokenBudgetHistoryCompactor,
    history_tokens,
    message_tokens,
    truncate_to_tokens,
)
from .events import (
    FinalAnswer,
    ObservationsFolded,
    ReasoningDelta,
    RoundEnded,
    RoundStarted,
    TextDelta,
    ToolCallDeltaEvent,
    ToolCallsReady,
    ToolCallStarted,
    ToolLoopEvent,
    ToolLoopEventListener,
    ToolResultReady,
)
from .loop import ToolLoop
from .models import (
    BudgetSource,
    HistoryPolicy,
    OnToolLoopEvent,
    ToolGuard,
    ToolLoopResult,
    ToolLoopStopReason,
    ToolObservation,
)

__all__ = [
    "SummarizeHistory",
    "TokenBudgetHistoryCompactor",
    "history_tokens",
    "message_tokens",
    "truncate_to_tokens",
    "BudgetSource",
    "FinalAnswer",
    "HistoryPolicy",
    "ObservationsFolded",
    "OnToolLoopEvent",
    "ReasoningDelta",
    "RoundEnded",
    "RoundStarted",
    "TextDelta",
    "ToolCallDeltaEvent",
    "ToolCallStarted",
    "ToolCallsReady",
    "ToolGuard",
    "ToolLoop",
    "ToolLoopResult",
    "ToolLoopEvent",
    "ToolLoopEventListener",
    "ToolLoopStopReason",
    "ToolObservation",
    "ToolResultReady",
]
