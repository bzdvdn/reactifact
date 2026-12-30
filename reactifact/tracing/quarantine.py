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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ..expectations.quarantine import QuarantineDispositionKind
from ._shared import like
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


@dataclass(frozen=True)
class QuarantineQueueQuery:
    """Shared WHERE/ORDER plan for the quarantine queue (SQLite or Postgres)."""

    where_sql: str
    args: tuple[Any, ...]
    sort_col: str
    direction: str


_QUARANTINE_SORT_COLUMNS = {
    "asked_at": "asked_at",
    "age_ms": "asked_at",
    "updated_at": "updated_at",
    "status": "disposition",
    "owner": "owner",
    "expectation_id": "expectation_id",
    "artifact_id": "artifact_id",
    "session_id": "session_id",
    "marker_id": "marker_id",
}


def build_quarantine_queue_query(
    *,
    scope: str | None = None,
    session_id: str | None = None,
    status: str | None = None,
    owner: str | None = None,
    q: str | None = None,
    min_age_ms: float | None = None,
    sort: str = "asked_at",
    order: str = "desc",
    placeholder: str = "?",
    now: datetime | None = None,
) -> QuarantineQueueQuery:
    """Builds the quarantine queue filter/args/sort for either SQL dialect."""
    moment = now or datetime.now(UTC)
    where: list[str] = []
    args: list[Any] = []
    p = placeholder
    if scope is not None:
        where.append(f"scope = {p}")
        args.append(scope)
    if session_id is not None:
        where.append(f"session_id = {p}")
        args.append(session_id)
    if status == "unresolved":
        where.append("disposition = ''")
    elif status == "resolved":
        where.append("disposition != ''")
    elif status in QUARANTINE_DISPOSITIONS:
        where.append(f"disposition = {p}")
        args.append(status)
    if owner is not None:
        where.append(f"owner = {p}")
        args.append(owner)
    if min_age_ms is not None:
        cutoff = _iso(moment - timedelta(milliseconds=min_age_ms))
        where.append(f"asked_at != '' AND asked_at <= {p}")
        args.append(cutoff)
    if q:
        pattern = like(q)
        where.append(
            "("
            f"marker_id LIKE {p} ESCAPE '!' OR expectation_id LIKE {p} ESCAPE '!' OR "
            f"artifact_id LIKE {p} ESCAPE '!' OR artifact_type LIKE {p} ESCAPE '!' OR "
            f"reason LIKE {p} ESCAPE '!' OR owner LIKE {p} ESCAPE '!' OR "
            f"session_id LIKE {p} ESCAPE '!' OR asked_agent LIKE {p} ESCAPE '!' OR "
            f"asked_in_run_id LIKE {p} ESCAPE '!' OR disposition_actor LIKE {p} ESCAPE '!' OR "
            f"disposition_reason LIKE {p} ESCAPE '!'"
            ")"
        )
        args.extend([pattern] * 11)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sort_col = _QUARANTINE_SORT_COLUMNS.get(sort, "asked_at")
    direction = "ASC" if order.lower() == "asc" else "DESC"
    return QuarantineQueueQuery(where_sql, tuple(args), sort_col, direction)


def quarantine_stats_sql(where_sql: str) -> str:
    """Aggregate counts SQL shared by SQLite and Postgres."""
    return (
        "SELECT COUNT(*), "
        "COALESCE(SUM(CASE WHEN disposition = '' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN disposition != '' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN disposition = 'acknowledged' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN disposition = 'compensated' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN disposition = 'released' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN disposition = 'expired' THEN 1 ELSE 0 END), 0), "
        "COUNT(DISTINCT session_id) "
        f"FROM quarantine_items{where_sql}"
    )


def quarantine_queue_payload(
    rows: Sequence[Sequence[Any]],
    stats_row: Sequence[Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Decodes projected rows + aggregate stats into the queue response."""
    moment = now or datetime.now(UTC)
    items = [
        decode_quarantine_row(
            dict(zip(QUARANTINE_COLUMNS, row, strict=False)), now=moment
        )
        for row in rows
    ]
    return {
        "items": items,
        "total": int(stats_row[0] or 0),
        "stats": {
            "total": int(stats_row[0] or 0),
            "unresolved": int(stats_row[1] or 0),
            "resolved": int(stats_row[2] or 0),
            "acknowledged": int(stats_row[3] or 0),
            "compensated": int(stats_row[4] or 0),
            "released": int(stats_row[5] or 0),
            "expired": int(stats_row[6] or 0),
            "sessions": int(stats_row[7] or 0),
        },
    }


def validate_quarantine_disposition(
    marker_id: str,
    *,
    disposition: str,
    actor: str,
    reason: str,
) -> tuple[str, str, str]:
    """Validates disposition inputs and returns stripped marker/actor/reason."""
    if disposition not in QUARANTINE_DISPOSITIONS:
        raise ValueError(
            "quarantine disposition must be one of: "
            f"{', '.join(QUARANTINE_DISPOSITIONS)}"
        )
    cleaned_marker = str(marker_id or "").strip()
    if not cleaned_marker:
        raise ValueError("marker_id must be non-empty")
    cleaned_actor = str(actor or "").strip()
    cleaned_reason = str(reason or "").strip()
    if not cleaned_actor:
        raise ValueError("quarantine disposition actor must be non-empty")
    if not cleaned_reason:
        raise ValueError("quarantine disposition reason must be non-empty")
    return cleaned_marker, cleaned_actor, cleaned_reason


def quarantine_disposition_where(
    marker_id: str,
    *,
    scope: str | None = None,
    session_id: str | None = None,
    placeholder: str = "?",
) -> tuple[str, tuple[Any, ...]]:
    """Where-clause + args for selecting/updating one marker disposition."""
    p = placeholder
    where = [f"marker_id = {p}"]
    args: list[Any] = [marker_id]
    if scope is not None:
        where.append(f"scope = {p}")
        args.append(scope)
    if session_id is not None:
        where.append(f"session_id = {p}")
        args.append(session_id)
    return " AND ".join(where), tuple(args)


__all__ = [
    "QUARANTINE_COLUMNS",
    "QUARANTINE_DISPOSITIONS",
    "QuarantineQueueQuery",
    "build_quarantine_queue_query",
    "decode_quarantine_row",
    "quarantine_disposition_where",
    "quarantine_queue_payload",
    "quarantine_stats_sql",
    "validate_quarantine_disposition",
    "merge_quarantine_row",
    "quarantine_patch_for_run",
    "quarantine_row_for_update",
]
