"""Derived quarantine queue projection shared by trace stores.

Trace stores keep a marker-centric `quarantine_items` row so the HITL inbox's
Quarantine tab and the CLI can show unclaimed payloads with owner, age and
status without scanning every span on each request. Rows are projected purely
from stored traces (`QuarantineMarker`, `QuarantineDisposition` and legacy
`QuarantineCompensation` writes); operator dispositions recorded in the
dashboard update the review row and never rewrite trace history.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..expectations.quarantine import QuarantineDispositionKind
from .models import ArtifactRef, RunTrace

#: Shared column order for the quarantine projection table (SQLite/Postgres).
QUARANTINE_COLUMNS: tuple[str, ...] = (
    "scope",
    "session_id",
    "marker_id",
    "expectation_id",
    "artifact_id",
    "artifact_type",
    "artifact_type_id",
    "artifact_version",
    "reason",
    "owner",
    "manifest_sha256",
    "propagated_from",
    "aggregate",
    "asked_in_run_id",
    "asked_agent",
    "asked_at",
    "disposition",
    "disposition_actor",
    "disposition_reason",
    "disposition_note",
    "disposed_at",
    "updated_at",
)

QUARANTINE_DISPOSITIONS: tuple[str, ...] = tuple(
    item.value for item in QuarantineDispositionKind
)

_TEXT_MARKER_FIELDS = (
    "expectation_id",
    "artifact_id",
    "artifact_type",
    "artifact_type_id",
    "reason",
    "owner",
    "manifest_sha256",
    "propagated_from",
    "aggregate",
)


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return moment.isoformat()
    return str(value)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _is_marker_ref(ref: ArtifactRef, parsed: Mapping[str, Any]) -> bool:
    if ref.data_type == "QuarantineMarker":
        return True
    if str(ref.artifact_id or "").startswith("quarantine:"):
        return True
    return (
        isinstance(parsed.get("expectation_id"), str)
        and "propagated_from" in parsed
        and "manifest_sha256" in parsed
    )


def _is_disposition_ref(ref: ArtifactRef) -> bool:
    if ref.data_type in ("QuarantineDisposition", "QuarantineCompensation"):
        return True
    artifact_id = str(ref.artifact_id or "")
    return artifact_id.startswith(
        ("quarantine-disposition:", "quarantine-compensation:")
    )


def quarantine_patch_for_run(trace: RunTrace) -> list[dict[str, Any]]:
    """Project one finished `RunTrace` into quarantine review-row patches."""
    started = _iso(trace.started_at)
    patches: dict[str, dict[str, Any]] = {}

    def ensure(marker_id: str) -> dict[str, Any]:
        patch = patches.setdefault(
            marker_id,
            {
                "scope": trace.scope,
                "session_id": trace.session_id,
                "marker_id": marker_id,
                "allow_create": True,
            },
        )
        return patch

    for span in trace.spans:
        for ref in span.writes:
            parsed = _parse_json(ref.data)
            if _is_marker_ref(ref, parsed):
                marker_id = str(ref.artifact_id or "")
                if not marker_id:
                    continue
                patch = ensure(marker_id)
                patch["marker_id"] = marker_id
                for key in _TEXT_MARKER_FIELDS:
                    value = parsed.get(key)
                    if isinstance(value, str) and value:
                        patch[key] = value
                version = parsed.get("artifact_version")
                if isinstance(version, int) and not isinstance(version, bool):
                    patch["artifact_version"] = version
                if not patch.get("asked_in_run_id"):
                    patch["asked_in_run_id"] = trace.id
                    patch["asked_agent"] = str(span.agent or "")
                    patch["asked_at"] = started
                patch["updated_at"] = max(str(patch.get("updated_at") or ""), started)
                continue
            if not _is_disposition_ref(ref):
                continue
            marker_id = str(parsed.get("marker_id") or "")
            if not marker_id:
                continue
            disposition = parsed.get("disposition")
            if ref.data_type == "QuarantineCompensation" or str(
                ref.artifact_id or ""
            ).startswith("quarantine-compensation:"):
                disposition = "compensated"
            if disposition not in QUARANTINE_DISPOSITIONS:
                continue
            patch = ensure(marker_id)
            patch["marker_id"] = marker_id
            patch["disposition"] = str(disposition)
            patch["disposition_actor"] = str(parsed.get("actor") or "")
            patch["disposition_reason"] = str(parsed.get("reason") or "")
            patch["disposition_note"] = str(parsed.get("note") or "")
            patch["disposed_at"] = started
            patch["updated_at"] = max(str(patch.get("updated_at") or ""), started)
    return list(patches.values())


def merge_quarantine_row(
    existing: Mapping[str, Any] | None,
    patch: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Merge one run's patch into a projected quarantine row."""
    if existing is None and not patch.get("allow_create"):
        return None
    row: dict[str, Any] = {column: "" for column in QUARANTINE_COLUMNS}
    row["artifact_version"] = 0
    if existing is not None:
        for column in QUARANTINE_COLUMNS:
            value = existing.get(column)
            if value is not None:
                row[column] = value
    row["scope"] = str(patch.get("scope") or row.get("scope") or "")
    row["session_id"] = str(patch.get("session_id") or row.get("session_id") or "")
    row["marker_id"] = str(patch.get("marker_id") or row.get("marker_id") or "")
    for key in _TEXT_MARKER_FIELDS:
        value = patch.get(key)
        if isinstance(value, str) and value:
            row[key] = value
    if "artifact_version" in patch and isinstance(patch["artifact_version"], int):
        row["artifact_version"] = patch["artifact_version"]
    elif not isinstance(row.get("artifact_version"), int):
        row["artifact_version"] = int(row.get("artifact_version") or 0)
    for key in ("asked_in_run_id", "asked_agent", "asked_at"):
        value = patch.get(key)
        if isinstance(value, str) and value and not row.get(key):
            row[key] = value
    disposition = patch.get("disposition")
    if isinstance(disposition, str) and disposition in QUARANTINE_DISPOSITIONS:
        disposed_at = str(patch.get("disposed_at") or "")
        current_at = str(row.get("disposed_at") or "")
        if not row.get("disposition") or disposed_at >= current_at:
            row["disposition"] = disposition
            row["disposition_actor"] = str(patch.get("disposition_actor") or "")
            row["disposition_reason"] = str(patch.get("disposition_reason") or "")
            row["disposition_note"] = str(patch.get("disposition_note") or "")
            row["disposed_at"] = disposed_at
    updated_at = patch.get("updated_at")
    if (
        isinstance(updated_at, str)
        and updated_at
        and (not row.get("updated_at") or updated_at >= str(row["updated_at"]))
    ):
        row["updated_at"] = updated_at
    return row


def quarantine_row_for_update(merged: Mapping[str, Any]) -> dict[str, Any]:
    """Return a column-complete dict for INSERT/UPDATE statements."""
    return {
        column: merged.get(column, 0 if column == "artifact_version" else "")
        for column in QUARANTINE_COLUMNS
    }


def decode_quarantine_row(
    row: Mapping[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Normalize a projected quarantine row into the API/UI JSON shape."""
    moment = now or datetime.now(UTC)
    asked_at = str(row.get("asked_at") or "")
    age_ms: float | None = None
    asked = _parse_dt(asked_at)
    if asked is not None:
        age_ms = max(0.0, (moment - asked).total_seconds() * 1000.0)
    marker_id = str(row.get("marker_id") or "")
    disposition = str(row.get("disposition") or "")
    return {
        "id": marker_id,
        "marker_id": marker_id,
        "scope": str(row.get("scope") or ""),
        "session_id": str(row.get("session_id") or ""),
        "expectation_id": str(row.get("expectation_id") or ""),
        "artifact_id": str(row.get("artifact_id") or ""),
        "artifact_type": str(row.get("artifact_type") or ""),
        "artifact_type_id": str(row.get("artifact_type_id") or ""),
        "artifact_version": int(row.get("artifact_version") or 0),
        "reason": str(row.get("reason") or ""),
        "owner": str(row.get("owner") or ""),
        "manifest_sha256": str(row.get("manifest_sha256") or ""),
        "propagated_from": str(row.get("propagated_from") or ""),
        "aggregate": str(row.get("aggregate") or ""),
        "asked_in_run_id": str(row.get("asked_in_run_id") or ""),
        "asked_agent": str(row.get("asked_agent") or ""),
        "asked_at": asked_at,
        "age_ms": round(age_ms, 1) if age_ms is not None else None,
        "status": disposition or "unresolved",
        "disposition": disposition,
        "disposition_actor": str(row.get("disposition_actor") or ""),
        "disposition_reason": str(row.get("disposition_reason") or ""),
        "disposition_note": str(row.get("disposition_note") or ""),
        "disposed_at": str(row.get("disposed_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


__all__ = [
    "QUARANTINE_COLUMNS",
    "QUARANTINE_DISPOSITIONS",
    "decode_quarantine_row",
    "merge_quarantine_row",
    "quarantine_patch_for_run",
    "quarantine_row_for_update",
]
