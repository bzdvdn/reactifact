"""reactifact's core public API.

Deliberately small: the primitives from the README's "Core primitives"
section, plus the everyday building blocks (tool calling, sessions, the LLM
provider protocol) most agents need regardless of what else they use.

Everything else — eval, tracing, checkpoint/branch backends beyond the
in-memory default, chat hooks (`ChatReply`, `ChatMemory`), tool loops
(`ToolUse`), provider specs, recipes, the adaptive scheduler, replay,
structured-LLM helpers, viz, prompts — is one
level down, in its own submodule (`reactifact.eval`, `reactifact.tracing`,
`reactifact.chat`, ...). Import it from there:

    from reactifact.structured import structured_llm
    from reactifact.tracing import TraceStore
    from reactifact.chat import ChatMemory

This keeps `dir(reactifact)` / editor autocomplete to what you need to build a
first agent, and keeps optional-dependency features (Postgres, FastAPI) out
of the names you see by default even though they were always cheap to import
(the driver itself is still lazily imported inside the class, see
`reactifact._extras`).
"""

from importlib.metadata import PackageNotFoundError as _PackageNotFoundError
from importlib.metadata import version as _distribution_version

from .application import Application
from .artifacts import Artifact, ArtifactConflict, ArtifactKey
from .branching import MergeConflict
from .budget import Budget, BudgetTracker, RunOutcome, RunStats
from .chat import Chat
from .commit import ContextCheckpoint
from .config import RunConfig
from .consume import (
    CORE_REPLAY_REASON_CODES,
    AmbiguousJoinError,
    Consume,
    IdempotentConsume,
    JoinCandidate,
    JoinCandidateDiff,
    LatestBy,
    ReplayDrift,
    ReplayMode,
    ReplayReasonCodeEntry,
    ReplayRecord,
    ReplayStateMismatch,
    classify_replay_reason_code,
    deprecate_replay_reason_code,
    export_replay_reason_codes,
    record_replay_provenance,
    register_replay_reason_code,
    verify_replay_state,
)
from .context import Context, ProvenanceLink, View
from .daemon import Daemon
from .decisions import Decision
from .di import Depends, Inject, Injected
from .effects import Effects, Handle
from .erasure import Tombstone
from .events import Event, EventType
from .expectations import (
    WAIVER_DISTINCT_APPROVER_REQUIRED,
    WAIVER_SELF_RENEWAL_REPEATED,
    AggregateExpectation,
    AggregateOp,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationOp,
    ExpectationRegistry,
    ExpectationResult,
    ExpectationStageAck,
    ExpectationViolation,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    QuarantineCompensation,
    QuarantineDisposition,
    QuarantineDispositionKind,
    QuarantineMarker,
    QuarantinePruneReport,
    QuarantineQueueEntry,
    QuarantineQueueStatus,
    QuarantineRetentionPolicy,
    WaiverPolicyViolation,
    build_expectation_manifest,
    evaluate_aggregate_expectation,
    evaluate_expectation,
    is_quarantined,
    prune_quarantine,
    quarantine_dispositions,
    quarantine_markers,
    quarantine_queue,
    quarantine_queue_entries,
    record_quarantine_compensation,
    record_quarantine_disposition,
    stage_ack_matches,
)
from .flow import (
    AnyOfPort,
    Deleted,
    Deletion,
    DeletionEvent,
    Flow,
    FlowStage,
    Human,
    InputPort,
    Linked,
    NodeHandle,
    Outbox,
    Port,
    TypeInfo,
    TypeRegistry,
    Unscoped,
    Updated,
)
from .interaction import Progress
from .interrupt import (
    AnswerValidationError,
    DispatchFailedError,
    DispatchOutcome,
    DispatchUnknownError,
    PendingAction,
    PendingQuestion,
    validate_answer,
)
from .invocation import Invocation, InvocationStore, current_invocation
from .logging import bind, configure_logging, get_logger
from .patches import Create, Delete, Link, Patch, Relation, Unlink, Update
from .policy import RetryPolicy
from .provenance import (
    CALCULATED_FROM,
    CONTRADICTED_BY,
    DERIVED_FROM,
    EXTRACTED_FROM,
    MATERIALIZED_FROM,
    REFUTED_BY,
    RESOLVED_FROM,
    SUPPORTED_BY,
    RelationName,
    RelationSpec,
    UnknownRelationError,
    register_relation,
)
from .providers import (
    EmbeddingProvider,
    FakeEmbedder,
    FakeLLM,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
    ToolCallDelta,
)
from .request import CurrentRequest, current_request
from .resources import (
    ResourceContext,
    ResourceKey,
    ResourceScope,
    ResourcesFactory,
    ResourcesSpec,
    RuntimeResources,
)
from .runtime import RunResult
from .session import Session, SessionStore, SessionView
from .subflow import SubflowResult, run_subflow
from .tools import FunctionTool, Tool, ToolError, ToolOutput, tool
from .triggers import Trigger
from .types import register as register_type
from .validate import (
    ValidationError,
    ValidationIssue,
    ValidationReport,
    validate_contracts,
)

try:
    __version__ = _distribution_version("reactifact")
except _PackageNotFoundError:  # source checkout without an installed distribution
    __version__ = "0.0.0"

__all__ = [
    "AnyOfPort",
    "DeletionEvent",
    "Flow",
    "FlowStage",
    "InputPort",
    "NodeHandle",
    "Port",
    "TypeInfo",
    "TypeRegistry",
    "Unscoped",
    "Updated",
    "Artifact",
    "ArtifactKey",
    "AmbiguousJoinError",
    "ArtifactConflict",
    "Tombstone",
    "Budget",
    "Chat",
    "BudgetTracker",
    "Context",
    "ProvenanceLink",
    "ContextCheckpoint",
    "Create",
    "Daemon",
    "Decision",
    "Delete",
    "Depends",
    "EmbeddingProvider",
    "Effects",
    "Human",
    "Deleted",
    "Deletion",
    "Event",
    "EventType",
    "AggregateExpectation",
    "AggregateOp",
    "Expectation",
    "ExpectationAction",
    "ExpectationManifest",
    "ExpectationOp",
    "ExpectationRegistry",
    "ExpectationResult",
    "ExpectationStageAck",
    "ExpectationViolation",
    "ExpectationWaiver",
    "ExpectationWaiverPolicy",
    "QuarantineCompensation",
    "QuarantineDisposition",
    "QuarantineDispositionKind",
    "QuarantineMarker",
    "QuarantinePruneReport",
    "QuarantineQueueEntry",
    "QuarantineQueueStatus",
    "QuarantineRetentionPolicy",
    "WAIVER_DISTINCT_APPROVER_REQUIRED",
    "WAIVER_SELF_RENEWAL_REPEATED",
    "WaiverPolicyViolation",
    "build_expectation_manifest",
    "evaluate_aggregate_expectation",
    "evaluate_expectation",
    "is_quarantined",
    "prune_quarantine",
    "quarantine_dispositions",
    "quarantine_markers",
    "quarantine_queue",
    "quarantine_queue_entries",
    "record_quarantine_compensation",
    "record_quarantine_disposition",
    "stage_ack_matches",
    "FakeEmbedder",
    "FakeLLM",
    "FunctionTool",
    "Handle",
    "Linked",
    "Link",
    "Message",
    "MergeConflict",
    "Inject",
    "Injected",
    "JoinCandidate",
    "JoinCandidateDiff",
    "LatestBy",
    "ReplayDrift",
    "ReplayMode",
    "ReplayReasonCodeEntry",
    "ReplayRecord",
    "ReplayStateMismatch",
    "CORE_REPLAY_REASON_CODES",
    "classify_replay_reason_code",
    "deprecate_replay_reason_code",
    "export_replay_reason_codes",
    "register_replay_reason_code",
    "record_replay_provenance",
    "verify_replay_state",
    "Invocation",
    "InvocationStore",
    "current_invocation",
    "Patch",
    "Application",
    "Outbox",
    "RunConfig",
    "AnswerValidationError",
    "DispatchFailedError",
    "DispatchOutcome",
    "DispatchUnknownError",
    "PendingAction",
    "PendingQuestion",
    "Progress",
    "SubflowResult",
    "Relation",
    "RelationName",
    "RelationSpec",
    "UnknownRelationError",
    "register_relation",
    "CurrentRequest",
    "ResourceKey",
    "ResourceScope",
    "RetryPolicy",
    "SUPPORTED_BY",
    "RESOLVED_FROM",
    "REFUTED_BY",
    "MATERIALIZED_FROM",
    "EXTRACTED_FROM",
    "DERIVED_FROM",
    "CONTRADICTED_BY",
    "CALCULATED_FROM",
    "RunOutcome",
    "RunResult",
    "RunStats",
    "ResourceContext",
    "ResourcesFactory",
    "ResourcesSpec",
    "RuntimeResources",
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "LLMResponseChunk",
    "ToolCallDelta",
    "Session",
    "SessionStore",
    "SessionView",
    "Tool",
    "ToolError",
    "ToolOutput",
    "Trigger",
    "Unlink",
    "Update",
    "ValidationError",
    "ValidationIssue",
    "ValidationReport",
    "View",
    "bind",
    "configure_logging",
    "current_request",
    "get_logger",
    "register_type",
    "run_subflow",
    "tool",
    "validate_answer",
    "validate_contracts",
]
