"""Explicit quarantine/taint markers and compensation records."""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel, ConfigDict

from ..artifacts import Artifact


class QuarantineMarker(BaseModel):
    """Explicit marker that a committed artifact failed a quarantine gate.

    Never retroactive: earlier commits are not deleted or rolled back. A
    consumer opts in with `quarantine_policy="skip"` (do not run on marked
    inputs) or `"propagate"` (mark its own outputs as descended from the
    quarantined input); default `"ignore"` preserves pre-0.47 behavior.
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
    """

    model_config = ConfigDict(extra="forbid")

    marker_id: str
    actor: str
    reason: str
    note: str = ""


def quarantine_markers(
    context: Any, artifact_id: str | None = None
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


def is_quarantined(context: Any, artifact_id: str) -> bool:
    """Whether `artifact_id` has an explicit quarantine marker in `context`."""
    return bool(quarantine_markers(context, artifact_id))


def record_quarantine_compensation(
    context: Any,
    marker_id: str,
    *,
    actor: str,
    reason: str,
    note: str = "",
) -> Artifact[QuarantineCompensation]:
    """Record an explicit compensation for a marker; no retroactive undo."""
    marker_ids = {artifact.id for artifact in context.list_artifacts(QuarantineMarker)}
    if marker_id not in marker_ids:
        raise ValueError(f"unknown quarantine marker {marker_id!r}")
    compensation = QuarantineCompensation(
        marker_id=marker_id,
        actor=actor,
        reason=reason,
        note=note,
    )
    existing = len(context.list_artifacts(QuarantineCompensation))
    return cast(
        "Artifact[QuarantineCompensation]",
        context.create(
            compensation, id=f"quarantine-compensation:{marker_id}:{existing + 1}"
        ),
    )


__all__ = [
    "QuarantineCompensation",
    "QuarantineMarker",
    "is_quarantined",
    "quarantine_markers",
    "record_quarantine_compensation",
]
