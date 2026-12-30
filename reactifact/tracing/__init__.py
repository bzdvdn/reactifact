"""Observability: traces of runs (§54).

Package: models (`models`), delivery (`tracer`), storage (`store`), UI
(`web` + `templates/traces.html`). The public API is re-exported here —
but without `web`, so that importing the package does not pull in FastAPI.
"""

from ..decisions import Decision
from ..observe import instrument_embedder, instrument_indexer
from ..tools import ToolRun
from .columns import TraceColumn, chat_columns
from .diff import TraceDiff, diff_traces, diff_traces_many
from .events import TraceEvent, TraceEventBus
from .langfuse import LangfuseTracer
from .models import (
    AgentContract,
    AgentSpan,
    ArtifactRef,
    LLMCall,
    OperationKind,
    OperationRun,
    RelationRef,
    RunTrace,
    StepRun,
    Tag,
    TagAssignment,
    TraceLimits,
)
from .otlp import OTLPTracer
from .postgres import PostgresStore
from .retention import RetentionPolicy
from .sampling import SamplingPolicy, keep_trace
from .store import (
    TraceAnnotator,
    TraceReader,
    TraceSink,
    TraceStore,
    TraceStoreProtocol,
)
from .timeline import build_session_timeline
from .tracer import CompositeTracer, RecordingLLM, RunTracer, Tracer

__all__ = [
    "AgentContract",
    "AgentSpan",
    "ArtifactRef",
    "CompositeTracer",
    "Decision",
    "LLMCall",
    "OperationKind",
    "OperationRun",
    "LangfuseTracer",
    "OTLPTracer",
    "PostgresStore",
    "RecordingLLM",
    "RelationRef",
    "RunTrace",
    "RunTracer",
    "StepRun",
    "Tag",
    "TagAssignment",
    "TraceAnnotator",
    "TraceColumn",
    "chat_columns",
    "RetentionPolicy",
    "SamplingPolicy",
    "TraceDiff",
    "TraceLimits",
    "TraceReader",
    "TraceSink",
    "TraceStore",
    "diff_traces",
    "diff_traces_many",
    "TraceEvent",
    "TraceEventBus",
    "instrument_embedder",
    "instrument_indexer",
    "keep_trace",
    "TraceStoreProtocol",
    "ToolRun",
    "Tracer",
    "build_session_timeline",
]
