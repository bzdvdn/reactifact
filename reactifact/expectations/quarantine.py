"""Explicit quarantine/taint markers, dispositions, queue and retention pruning."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..artifacts import Artifact
from ..context import Context
from ..hashing import canonical_json

QuarantineDispositionKind = Literal[
    "compensated", "released", "acknowledged", "expired"
]
_QUARANTINE_DISPOSITIONS: tuple[str, ...] = (
    "compensated",
    "released",
    "acknowledged",
    "expired",
)


class QuarantineMarker(BaseModel):
    """Explicit marker that a committed artifact failed a quarantine gate.

    Never retroactive: earlier commits are not deleted or rolled back. A
    consumer opts in with `quarantine_policy="skip"` (do not run on marked
    inputs) or `"propagate"` (propagate the taint to its own outputs);
    default `"ignore"` preserves pre-0.47 observation-only behavior.
    Dispositions and retention pruning are explicit app-owned operations.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    expectation_id: str
    artifact_id: str = ""
    artifact_type: str = ""
    artifact_type_id: str = ""
    artifact_version: int = 0
    reason: str = ""
    manifest_sha256: str = ""
    propagated_from: str = ""
    aggregate: str = ""


class QuarantineCompensation(BaseModel):
    """Explicit compensation record for a quarantined artifact/marker.

    A compensation is an application-owned compensating action recorded as a
    new artifact; it never pretends to erase or rewrite the original commit.
    It also serves as a `compensated` resolution for queue/retention helpers.
    """

    model_config = ConfigDict(extra="forbid")

    marker_id: str
    actor: str
    reason: str
    note: str = ""


class QuarantineDisposition(BaseModel):
    """Append-only explicit disposition/claim for one quarantine marker.

    `disposition` is `compensated`, `released`, `acknowledged` or `expired`.
    The latest record is the marker's resolution; earlier markers without one
    (or without a `QuarantineCompensation`) stay in `quarantine_queue`.
    """

    model_config = ConfigDict(extra="forbid")

    marker_id: str
    disposition: QuarantineDispositionKind
    actor: str
    reason: str
    note: str = ""


class QuarantineRetentionPolicy(BaseModel):
    """Retention settings for `prune_quarantine`.

    `unresolved="refuse"` (default) never erases the payload of an unclaimed
    marker; `"expire"` allows retention to erase old unresolved payloads and
    record an `expired` disposition. `keep_markers=True` leaves the marker
    audit evidence in the Context after its payload is erased.
    """

    model_config = ConfigDict(extra="forbid")

    max_age_days: int = 30
    unresolved: Literal["refuse", "expire"] = "refuse"
    keep_markers: bool = True
    absolute_limit: int = 1000
    max_fraction: float = 1.0

    @field_validator("max_age_days")
    @classmethod
    def _non_negative_age(cls, value: int) -> int:
        if value < 0:
            raise ValueError("max_age_days must be >= 0")
        return value

    @field_validator("absolute_limit")
    @classmethod
    def _non_negative_limit(cls, value: int) -> int:
        if value < 0:
            raise ValueError("absolute_limit must be >= 0")
        return value

    @field_validator("max_fraction")
    @classmethod
    def _valid_fraction(cls, value: float) -> float:
        if not 0 < value <= 1:
            raise ValueError("max_fraction must be in (0, 1]")
        return value


class QuarantinePruneReport(BaseModel):
    """Dry-run/actual retention report for quarantine markers/payloads."""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    as_of: str = ""
    cutoff: str = ""
    total_markers: int = 0
    candidate_count: int = 0
    selected_count: int = 0
    erased_count: int = 0
    deletion_cap: int = 0
    digest: str = ""
    refused: list[dict[str, str]] = Field(default_factory=list)
    selected: list[dict[str, str]] = Field(default_factory=list)


def quarantine_markers(
    context: Context, artifact_id: str | None = None
) -> list[Artifact[QuarantineMarker]]:
    """Return quarantine markers in `context`, optionally for one artifact."""
    markers = list(context.list_artifacts(QuarantineMarker))
    if artifact_id is not None:
        markers = [
            artifact
            for artifact in markers
            if artifact.data.artifact_id == artifact_id or artifact.id == artifact_id
        ]
    return markers


def is_quarantined(context: Context, artifact_id: str) -> bool:
    """Whether `artifact_id` has a quarantine marker in the context."""
    return bool(quarantine_markers(context, artifact_id))


def quarantine_dispositions(
    context: Context, marker_id: str | None = None
) -> list[Artifact[QuarantineDisposition]]:
    """Return explicit disposition records, optionally for one marker."""
    dispositions = list(context.list_artifacts(QuarantineDisposition))
    if marker_id is not None:
        dispositions = [
            artifact
            for artifact in dispositions
            if artifact.data.marker_id == marker_id
        ]
    return dispositions


def _resolved_marker_ids(context: Context) -> set[str]:
    resolved = {
        artifact.data.marker_id
        for artifact in context.list_artifacts(QuarantineCompensation)
    }
    resolved.update(
        artifact.data.marker_id
        for artifact in context.list_artifacts(QuarantineDisposition)
    )
    return resolved


def quarantine_queue(
    context: Context,
    *,
    include_propagated: bool = True,
) -> list[Artifact[QuarantineMarker]]:
    """Return unresolved quarantine markers (the actionable quarantine queue).

    A marker leaves the queue once a `QuarantineDisposition` or legacy
    `QuarantineCompensation` references it. `include_propagated=False` filters
    markers created by `quarantine_policy="propagate"`.
    """
    resolved = _resolved_marker_ids(context)
    queue = [
        marker for marker in quarantine_markers(context) if marker.id not in resolved
    ]
    if not include_propagated:
        queue = [marker for marker in queue if not marker.data.propagated_from]
    return queue


def record_quarantine_disposition(
    context: Context,
    marker_id: str,
    *,
    disposition: QuarantineDispositionKind,
    actor: str,
    reason: str,
    note: str = "",
) -> Artifact[QuarantineDisposition]:
    """Record an explicit append-only disposition/claim for a marker."""
    if disposition not in _QUARANTINE_DISPOSITIONS:
        raise ValueError(
            "quarantine disposition must be one of: "
            f"{', '.join(_QUARANTINE_DISPOSITIONS)}"
        )
    marker_ids = {artifact.id for artifact in quarantine_markers(context)}
    if marker_id not in marker_ids:
        raise ValueError(f"unknown quarantine marker {marker_id!r}")
    existing = quarantine_dispositions(context, marker_id)
    data = QuarantineDisposition(
        marker_id=marker_id,
        disposition=disposition,
        actor=actor,
        reason=reason,
        note=note,
    )
    return context.create(
        data,
        id=f"quarantine-disposition:{marker_id}:{len(existing) + 1}",
    )


def record_quarantine_compensation(
    context: Context,
    marker_id: str,
    *,
    actor: str,
    reason: str,
    note: str = "",
) -> Artifact[QuarantineCompensation]:
    """Record an explicit compensation for a marker; no retroactive undo."""
    marker_ids = {artifact.id for artifact in quarantine_markers(context)}
    if marker_id not in marker_ids:
        raise ValueError(f"unknown quarantine marker {marker_id!r}")
    compensation = QuarantineCompensation(
        marker_id=marker_id,
        actor=actor,
        reason=reason,
        note=note,
    )
    existing = len(context.list_artifacts(QuarantineCompensation))
    return context.create(
        compensation, id=f"quarantine-compensation:{marker_id}:{existing + 1}"
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def prune_quarantine(
    context: Context,
    *,
    policy: QuarantineRetentionPolicy | None = None,
    now: datetime | None = None,
    dry_run: bool = True,
    protected_ids: Iterable[str] = (),
) -> QuarantinePruneReport:
    """Explicitly prune quarantined payloads using an age policy.

    Never auto-runs inside the reactive runtime. `now` defaults to current
    UTC; pass it explicitly for deterministic/admin runs. Defaults refuse
    unresolved markers; `policy.unresolved="expire"` allows erasing old
    unclaimed payloads and records an `expired` disposition. Payloads are
    erased through `Context.erase(..., reason="quarantine-retention")`, which
    leaves a content-free `Tombstone`; markers stay by default
    (`policy.keep_markers=True`). Forks and external copies are not reached —
    the caller persists the Context and owns those stores.
    """
    active = policy or QuarantineRetentionPolicy()
    if not isinstance(active, QuarantineRetentionPolicy):
        raise TypeError("policy must be a QuarantineRetentionPolicy")
    protected = {str(value) for value in protected_ids}
    as_of_dt = _utc(now) if now is not None else datetime.now(UTC)
    cutoff_dt = as_of_dt - timedelta(days=active.max_age_days)
    as_of_raw = as_of_dt.isoformat()
    cutoff_raw = cutoff_dt.isoformat()

    markers = sorted(quarantine_markers(context), key=lambda artifact: artifact.id)
    total_markers = len(markers)
    resolved_ids = _resolved_marker_ids(context)
    groups: dict[str, list[Artifact[QuarantineMarker]]] = {}
    for marker in markers:
        target = marker.data.artifact_id
        if not target:
            continue
        groups.setdefault(target, []).append(marker)

    candidates: list[tuple[str, list[Artifact[QuarantineMarker]]]] = []
    refused: list[dict[str, str]] = []
    for target in sorted(groups):
        group = sorted(groups[target], key=lambda artifact: artifact.id)
        is_protected = (
            target in protected
            or any(marker.id in protected for marker in group)
            or any(
                marker.data.propagated_from in protected
                for marker in group
                if marker.data.propagated_from
            )
        )
        if is_protected:
            refused.extend(
                {
                    "key": marker.id,
                    "marker_id": marker.id,
                    "artifact_id": target,
                    "reason": "protected_id",
                }
                for marker in group
            )
            continue
        if context.get(target) is None:
            refused.extend(
                {
                    "key": marker.id,
                    "marker_id": marker.id,
                    "artifact_id": target,
                    "reason": "missing_payload",
                }
                for marker in group
            )
            continue
        group_created = max(_utc(marker.created_at) for marker in group)
        if group_created >= cutoff_dt:
            continue
        unresolved = [marker for marker in group if marker.id not in resolved_ids]
        if unresolved and active.unresolved == "refuse":
            for marker in group:
                reason = (
                    "unresolved"
                    if marker.id not in resolved_ids
                    else "blocked_by_unresolved"
                )
                refused.append(
                    {
                        "key": marker.id,
                        "marker_id": marker.id,
                        "artifact_id": target,
                        "reason": reason,
                    }
                )
            continue
        candidates.append((target, group))

    cap = min(
        max(0, active.absolute_limit),
        max(0, int(total_markers * active.max_fraction)),
    )
    selected_groups = candidates[:cap] if cap else []
    selected_markers = [
        marker
        for _, group in selected_groups
        for marker in sorted(group, key=lambda artifact: artifact.id)
    ]
    selected = [
        {
            "key": marker.id,
            "marker_id": marker.id,
            "artifact_id": marker.data.artifact_id,
        }
        for marker in selected_markers
    ]
    digest_payload = {
        "as_of": as_of_raw,
        "cutoff": cutoff_raw,
        "selected": selected,
    }
    digest = hashlib.sha256(canonical_json(digest_payload).encode("utf-8")).hexdigest()
    report = QuarantinePruneReport(
        dry_run=dry_run,
        as_of=as_of_raw,
        cutoff=cutoff_raw,
        total_markers=total_markers,
        candidate_count=sum(len(group) for _, group in candidates),
        selected_count=len(selected_markers),
        erased_count=0,
        deletion_cap=cap,
        digest=digest,
        refused=refused,
        selected=selected,
    )
    if dry_run or not selected_groups:
        return report

    erased = 0
    for target, group in selected_groups:
        if context.erase(target, reason="quarantine-retention") is not None:
            erased += 1
        for marker in sorted(group, key=lambda artifact: artifact.id):
            if marker.id not in resolved_ids and active.unresolved == "expire":
                record_quarantine_disposition(
                    context,
                    marker.id,
                    disposition="expired",
                    actor="quarantine-retention",
                    reason=f"retention expired after {active.max_age_days} days",
                )
            if not active.keep_markers:
                context.erase(marker.id, reason="quarantine-retention")
    return report.model_copy(update={"erased_count": erased})


__all__ = [
    "QuarantineCompensation",
    "QuarantineDisposition",
    "QuarantineDispositionKind",
    "QuarantineMarker",
    "QuarantinePruneReport",
    "QuarantineRetentionPolicy",
    "is_quarantined",
    "prune_quarantine",
    "quarantine_dispositions",
    "quarantine_markers",
    "quarantine_queue",
    "record_quarantine_compensation",
    "record_quarantine_disposition",
]
