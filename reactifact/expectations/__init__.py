"""Typed artifact-level expectations attached to Flow nodes.

An `Expectation` is a pre-registered check over an artifact produced by a node.
Expectations are evaluated before the runtime commits the node's patch:

- `ExpectationAction.BLOCK` raises `ExpectationViolation` (no commit);
- `ExpectationAction.FLAG` records a typed `ExpectationResult` artifact and a
  trace decision, letting the run continue for adversarial/post-hoc analysis.

The flow's `ExpectationManifest` is content-addressed and recorded in the
Context/receipt before execution, so a receipt can be checked against the
expectations that were committed to in advance.
"""

from __future__ import annotations

from .evaluation import evaluate_aggregate_expectation, evaluate_expectation
from .models import (
    AggregateExpectation,
    AggregateOp,
    ArtifactTypeField,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationOp,
    ExpectationRegistry,
    ExpectationResult,
    ExpectationViolation,
    build_expectation_manifest,
)
from .quarantine import (
    QuarantineCompensation,
    QuarantineDisposition,
    QuarantineDispositionKind,
    QuarantineMarker,
    QuarantinePruneReport,
    QuarantineQueueEntry,
    QuarantineQueueStatus,
    QuarantineRetentionPolicy,
    is_quarantined,
    prune_quarantine,
    quarantine_dispositions,
    quarantine_markers,
    quarantine_queue,
    quarantine_queue_entries,
    record_quarantine_compensation,
    record_quarantine_disposition,
)
from .stages import ExpectationStageAck, stage_ack_matches
from .waivers import (
    WAIVER_DISTINCT_APPROVER_REQUIRED,
    WAIVER_SELF_RENEWAL_REPEATED,
    ExpectationWaiver,
    ExpectationWaiverPolicy,
    WaiverPolicyViolation,
    WaiverRenewalStatus,
    check_waiver_renewal_policy,
    waiver_renewal_statuses,
)

__all__ = [
    "AggregateExpectation",
    "AggregateOp",
    "ArtifactTypeField",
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
    "WaiverRenewalStatus",
    "build_expectation_manifest",
    "check_waiver_renewal_policy",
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
    "waiver_renewal_statuses",
]
