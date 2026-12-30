"""Derived HITL ledger helpers shared by trace stores.

The runtime records explicit HITL links on `RunTrace` (which run asked a
`PendingQuestion` and which run resumed it). Trace stores also maintain a
question-centric `hitl_questions` row per question so a busy HITL application
can query waiting questions, timings and answers without scanning spans on every
dashboard request.

Everything here is a pure projection of stored trace data: legacy spans with
`PendingQuestion` writes/read-answered refs are still recognised, and the merge
is monotonic (an answered question is never flipped back to waiting by a late
read of an older version).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ._shared import like
from .models import ArtifactRef, RunTrace

#: Shared column order for the HITL ledger table (SQLite/Postgres).
HITL_COLUMNS: tuple[str, ...] = (
    "scope",
    "session_id",
    "question_id",
    "kind",
    "question",
    "notes",
    "resolution_schema",
    "answered",
    "asked_in_run_id",
    "asked_agent",
    "asked_outcome",
    "asked_at",
    "answered_in_run_id",
    "answered_run_ids",
    "answered_outcome",
    "answered_at",
    "answer_artifact_id",
    "resolution",
    "resolution_data",
    "resolved_at",
    "wait_ms",
    "expires_at",
    "requested_by",
    "requested_channel",
    "answered_by",
    "answer_channel",
    "updated_at",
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


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return moment.isoformat()
    return str(value)


def parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _is_question_ref(ref: ArtifactRef) -> bool:
    if ref.data_type == "PendingQuestion":
        return True
    if str(ref.artifact_id or "").startswith("pendingquestion:"):
        return True
    parsed = _parse_json(ref.data)
    return (
        isinstance(parsed.get("question"), str)
        and "answered" in parsed
        and "resolution" in parsed
    )


def _is_human_ref(ref: ArtifactRef) -> bool:
    return str(ref.artifact_id or "").startswith("human:")


def _meta(metadata: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _expires_at(parsed: Mapping[str, Any], notes: Mapping[str, Any]) -> str:
    for key in ("expires_at", "deadline", "due_at"):
        value = parsed.get(key)
        if parse_iso(value) is not None:
            return _iso(value)
    for key in ("expires_at", "deadline", "due_at"):
        value = notes.get(key)
        if parse_iso(value) is not None:
            return _iso(value)
    return ""


def hitl_patch_for_run(trace: RunTrace) -> list[dict[str, Any]]:
    """Projects one finished `RunTrace` into per-question ledger patches.

    The returned dicts are merged into `hitl_questions` by the store; each
    carries `question_id` plus the fields this run observed. A patch from a
    legacy read-only reference is marked `allow_create=False` so it can only
    enrich an existing question, never invent a waiting question out of an
    unrelated historical read.
    """
    started = _iso(trace.started_at)
    metadata = dict(trace.metadata)
    requested_by = _meta(
        metadata, "requested_by", "asked_by", "user", "actor", "user_id"
    )
    answered_by = _meta(metadata, "answered_by", "user", "actor", "user_id")
    channel = _meta(metadata, "channel", "source")
    answer_channel = _meta(metadata, "answer_channel", "channel", "source")

    explicit_asked = [qid for qid in dict.fromkeys(trace.asked_question_ids) if qid]
    explicit_resumed = [qid for qid in dict.fromkeys(trace.resumed_question_ids) if qid]
    if trace.resumed_question_id and trace.resumed_question_id not in explicit_resumed:
        explicit_resumed.append(trace.resumed_question_id)

    question_data: dict[str, dict[str, Any]] = {}
    question_versions: dict[str, int] = {}
    ask_agent: dict[str, str] = {}
    human_answers: dict[str, ArtifactRef] = {}
    resumed = list(explicit_resumed)

    for span in trace.spans:
        for ref in [*span.reads, *span.writes]:
            if _is_question_ref(ref):
                qid = str(ref.artifact_id)
                version = int(ref.version or 0)
                if version >= question_versions.get(qid, -1):
                    question_data[qid] = _parse_json(ref.data)
                    question_versions[qid] = version
                if ref in span.writes and ref.op_type in ("create", ""):
                    ask_agent.setdefault(qid, str(span.agent or ""))
        for ref in span.writes:
            if _is_human_ref(ref):
                qid = str(ref.artifact_id)[6:]
                human_answers[qid] = ref
                if qid not in resumed:
                    resumed.append(qid)
        for relation in span.relations:
            if str(relation.source_id).startswith("human:"):
                qid = relation.target_id or str(relation.source_id)[6:]
                if qid and qid not in resumed:
                    resumed.append(qid)

    asked = list(explicit_asked)
    for span in trace.spans:
        for ref in span.writes:
            if (
                _is_question_ref(ref)
                and ref.op_type in ("create", "")
                and ref.artifact_id not in asked
            ):
                asked.append(str(ref.artifact_id))
                ask_agent.setdefault(str(ref.artifact_id), str(span.agent or ""))

    patches: dict[str, dict[str, Any]] = {}

    def ensure(qid: str, *, allow_create: bool = False) -> dict[str, Any]:
        patch = patches.setdefault(
            qid,
            {
                "question_id": qid,
                "scope": trace.scope,
                "session_id": trace.session_id,
                "allow_create": False,
            },
        )
        if allow_create:
            patch["allow_create"] = True
        return patch

    for qid in asked:
        patch = ensure(qid, allow_create=True)
        patch["asked_in_run_id"] = trace.id
        patch["asked_at"] = started
        patch["asked_outcome"] = trace.outcome
        if ask_agent.get(qid):
            patch["asked_agent"] = ask_agent[qid]
        if requested_by:
            patch["requested_by"] = requested_by
        if channel:
            patch["requested_channel"] = channel

    for qid, parsed in question_data.items():
        patch = ensure(qid, allow_create=qid in asked or qid in resumed)
        for key in ("question", "kind"):
            value = parsed.get(key)
            if isinstance(value, str) and value:
                patch[key] = value
        notes = parsed.get("notes")
        if isinstance(notes, Mapping):
            patch["notes"] = dict(notes)
        schema = parsed.get("resolution_schema")
        if isinstance(schema, Mapping):
            patch["resolution_schema"] = dict(schema)
        resolution_data = parsed.get("resolution_data")
        if isinstance(resolution_data, Mapping):
            patch["resolution_data"] = dict(resolution_data)
        if "resolution" in parsed and isinstance(parsed.get("resolution"), str):
            patch["resolution"] = parsed["resolution"]
        if parsed.get("resolved_at") is not None:
            patch["resolved_at"] = _iso(parsed["resolved_at"])
        expires = _expires_at(parsed, notes if isinstance(notes, Mapping) else {})
        if expires:
            patch["expires_at"] = expires
        if bool(parsed.get("answered")):
            patch["answered"] = True

    for qid in resumed:
        patch = ensure(qid, allow_create=True)
        apply_answer = True
        if qid in question_data and qid not in explicit_resumed:
            apply_answer = True
        if apply_answer:
            patch["answered_in_run_id"] = trace.id
            patch["answered_run_ids"] = [trace.id]
            patch["answered_at"] = started
            patch["answered_outcome"] = trace.outcome
            patch["answered"] = True
            if answered_by:
                patch["answered_by"] = answered_by
            if answer_channel:
                patch["answer_channel"] = answer_channel

    for qid, ref in human_answers.items():
        patch = ensure(qid, allow_create=True)
        patch["answer_artifact_id"] = ref.artifact_id
        patch["answered"] = True
        if "answered_by" not in patch and answered_by:
            patch["answered_by"] = answered_by

    # A legacy answer run may only have an answered PendingQuestion read (no
    # explicit resumed marker / human artifact). Offer it as a candidate; the
    # store applies it only if the question row already exists and is waiting.
    for qid, parsed in question_data.items():
        if not bool(parsed.get("answered")):
            continue
        candidate_patch = patches.get(qid)
        if candidate_patch is None:
            continue
        if qid in explicit_asked or candidate_patch.get("answered_in_run_id"):
            continue
        if candidate_patch.get("asked_in_run_id") == trace.id:
            continue
        candidate_patch["legacy_answer_candidate"] = True
        candidate_patch["legacy_answer_run_id"] = trace.id
        candidate_patch["legacy_answered_at"] = started
        candidate_patch["legacy_answered_outcome"] = trace.outcome
        if answered_by:
            candidate_patch["legacy_answered_by"] = answered_by
        if answer_channel:
            candidate_patch["legacy_answer_channel"] = answer_channel

    return list(patches.values())


def _row_json(row: Mapping[str, Any], key: str, default: Any) -> Any:
    value = row.get(key)
    if value is None:
        return default
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return default
        return decoded if isinstance(decoded, type(default)) else default
    return value if isinstance(value, type(default)) else default


def decode_hitl_row(
    row: Mapping[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Normalizes a DB ledger row into the dashboard/API JSON shape."""
    moment = now or datetime.now(UTC)
    answered = bool(row.get("answered"))
    expires_at = str(row.get("expires_at") or "")
    status = "answered" if answered else "waiting"
    if not answered and expires_at:
        expires = parse_iso(expires_at)
        if expires is not None and expires <= moment:
            status = "expired"
    asked_at = str(row.get("asked_at") or "")
    wait_ms = row.get("wait_ms")
    if wait_ms is None and asked_at:
        asked = parse_iso(asked_at)
        if asked is not None:
            end = parse_iso(row.get("resolved_at") or row.get("answered_at")) or moment
            wait_ms = max(0.0, (end - asked).total_seconds() * 1000.0)
    qid = str(row.get("question_id") or "")
    return {
        "id": qid,
        "question_id": qid,
        "scope": str(row.get("scope") or ""),
        "session_id": str(row.get("session_id") or ""),
        "kind": str(row.get("kind") or ""),
        "question": str(row.get("question") or ""),
        "notes": _row_json(row, "notes", {}),
        "resolution_schema": _row_json(row, "resolution_schema", {}) or None,
        "status": status,
        "answered": answered,
        "asked_in_run_id": str(row.get("asked_in_run_id") or ""),
        "asked_agent": str(row.get("asked_agent") or ""),
        "asked_outcome": str(row.get("asked_outcome") or ""),
        "asked_at": asked_at,
        "answered_in_run_id": str(row.get("answered_in_run_id") or ""),
        "answered_in_run_ids": [
            str(item)
            for item in _as_list(row.get("answered_run_ids"))
            if item is not None
        ],
        "answered_outcome": str(row.get("answered_outcome") or ""),
        "answered_at": str(row.get("answered_at") or ""),
        "answer_artifact_id": str(row.get("answer_artifact_id") or ""),
        "resolution": row.get("resolution"),
        "resolution_data": _row_json(row, "resolution_data", {}) or None,
        "resolved_at": row.get("resolved_at"),
        "wait_ms": round(float(wait_ms), 1) if wait_ms is not None else None,
        "expires_at": expires_at,
        "requested_by": str(row.get("requested_by") or ""),
        "requested_channel": str(row.get("requested_channel") or ""),
        "answered_by": str(row.get("answered_by") or ""),
        "answer_channel": str(row.get("answer_channel") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


def merge_hitl_row(
    existing: Mapping[str, Any] | None,
    patch: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Merges one run's patch into a ledger row (None if not creatable)."""
    if existing is None and not patch.get("allow_create"):
        return None
    row: dict[str, Any] = {
        "scope": str(patch.get("scope") or (existing or {}).get("scope") or ""),
        "session_id": str(
            patch.get("session_id") or (existing or {}).get("session_id") or ""
        ),
        "question_id": str(patch.get("question_id") or ""),
        "kind": "",
        "question": "",
        "notes": {},
        "resolution_schema": {},
        "answered": False,
        "asked_in_run_id": "",
        "asked_agent": "",
        "asked_outcome": "",
        "asked_at": "",
        "answered_in_run_id": "",
        "answered_run_ids": [],
        "answered_outcome": "",
        "answered_at": "",
        "answer_artifact_id": "",
        "resolution": None,
        "resolution_data": {},
        "resolved_at": None,
        "wait_ms": None,
        "expires_at": "",
        "requested_by": "",
        "requested_channel": "",
        "answered_by": "",
        "answer_channel": "",
        "updated_at": "",
    }
    if existing is not None:
        base = dict(existing)
        base["notes"] = _row_json(base, "notes", {})
        base["resolution_schema"] = _row_json(base, "resolution_schema", {})
        base["resolution_data"] = _row_json(base, "resolution_data", {})
        base["answered_run_ids"] = [
            str(item)
            for item in _as_list(base.get("answered_run_ids"))
            if item is not None
        ]
        base["answered"] = bool(base.get("answered"))
        row.update({key: base.get(key, value) for key, value in row.items()})

    for key in ("question", "kind"):
        if isinstance(patch.get(key), str) and patch[key]:
            row[key] = patch[key]
    if isinstance(patch.get("notes"), Mapping):
        row["notes"] = dict(patch["notes"])
    if isinstance(patch.get("resolution_schema"), Mapping):
        row["resolution_schema"] = dict(patch["resolution_schema"])
    if isinstance(patch.get("resolution_data"), Mapping):
        row["resolution_data"] = dict(patch["resolution_data"])
    if isinstance(patch.get("resolution"), str):
        row["resolution"] = patch["resolution"]
    for key in ("resolved_at", "expires_at"):
        if patch.get(key):
            row[key] = patch[key]
    if patch.get("answered") is True:
        row["answered"] = True

    if patch.get("asked_in_run_id"):
        if not row.get("asked_in_run_id"):
            row["asked_in_run_id"] = str(patch["asked_in_run_id"])
        if patch.get("asked_at") and not row.get("asked_at"):
            row["asked_at"] = str(patch["asked_at"])
        if patch.get("asked_outcome"):
            row["asked_outcome"] = str(patch["asked_outcome"])
        if patch.get("asked_agent") and not row.get("asked_agent"):
            row["asked_agent"] = str(patch["asked_agent"])
    for key in ("requested_by", "requested_channel"):
        if patch.get(key) and not row.get(key):
            row[key] = str(patch[key])

    answer_run = str(patch.get("answered_in_run_id") or "")
    answer_at = str(patch.get("answered_at") or "")
    answer_outcome = str(patch.get("answered_outcome") or "")
    answer_by = str(patch.get("answered_by") or "")
    answer_channel_value = str(patch.get("answer_channel") or "")
    if (
        not answer_run
        and patch.get("legacy_answer_candidate")
        and row.get("asked_in_run_id")
        and not row.get("answered_in_run_id")
        and row.get("asked_in_run_id") != patch.get("legacy_answer_run_id")
    ):
        answer_run = str(patch.get("legacy_answer_run_id") or "")
        answer_at = str(patch.get("legacy_answered_at") or "")
        answer_outcome = str(patch.get("legacy_answered_outcome") or "")
        answer_by = str(patch.get("legacy_answered_by") or "")
        answer_channel_value = str(patch.get("legacy_answer_channel") or "")
    if answer_run:
        row["answered"] = True
        if not row.get("answered_in_run_id"):
            row["answered_in_run_id"] = answer_run
        if answer_at and not row.get("answered_at"):
            row["answered_at"] = answer_at
        if answer_outcome:
            row["answered_outcome"] = answer_outcome
        if answer_by:
            row["answered_by"] = answer_by
        if answer_channel_value:
            row["answer_channel"] = answer_channel_value
        ids = list(row.get("answered_run_ids") or [])
        for qid_run in [*(patch.get("answered_run_ids") or []), answer_run]:
            if isinstance(qid_run, str) and qid_run and qid_run not in ids:
                ids.append(qid_run)
        row["answered_run_ids"] = ids
    if patch.get("answer_artifact_id"):
        row["answer_artifact_id"] = str(patch["answer_artifact_id"])

    if row.get("answered"):
        asked = parse_iso(row.get("asked_at"))
        finished = parse_iso(row.get("resolved_at") or row.get("answered_at"))
        if asked is not None and finished is not None:
            row["wait_ms"] = max(0.0, (finished - asked).total_seconds() * 1000.0)
    row["updated_at"] = _iso(now or datetime.now(UTC))
    return row


def hitl_row_for_update(row: Mapping[str, Any]) -> dict[str, Any]:
    """Prepares a merged row for DB persistence (JSON columns as Python)."""
    return {
        "scope": str(row.get("scope") or ""),
        "session_id": str(row.get("session_id") or ""),
        "question_id": str(row.get("question_id") or ""),
        "kind": str(row.get("kind") or ""),
        "question": str(row.get("question") or ""),
        "notes": dict(row.get("notes") or {}),
        "resolution_schema": dict(row.get("resolution_schema") or {}),
        "answered": 1 if row.get("answered") else 0,
        "asked_in_run_id": str(row.get("asked_in_run_id") or ""),
        "asked_agent": str(row.get("asked_agent") or ""),
        "asked_outcome": str(row.get("asked_outcome") or ""),
        "asked_at": str(row.get("asked_at") or ""),
        "answered_in_run_id": str(row.get("answered_in_run_id") or ""),
        "answered_run_ids": list(row.get("answered_run_ids") or []),
        "answered_outcome": str(row.get("answered_outcome") or ""),
        "answered_at": str(row.get("answered_at") or ""),
        "answer_artifact_id": str(row.get("answer_artifact_id") or ""),
        "resolution": row.get("resolution"),
        "resolution_data": dict(row.get("resolution_data") or {}),
        "resolved_at": row.get("resolved_at"),
        "wait_ms": row.get("wait_ms"),
        "expires_at": str(row.get("expires_at") or ""),
        "requested_by": str(row.get("requested_by") or ""),
        "requested_channel": str(row.get("requested_channel") or ""),
        "answered_by": str(row.get("answered_by") or ""),
        "answer_channel": str(row.get("answer_channel") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


@dataclass(frozen=True)
class HitlQueueQuery:
    """Shared WHERE/ORDER plan for the HITL ledger (SQLite or Postgres)."""

    where_sql: str
    args: tuple[Any, ...]
    sort_col: str
    direction: str
    now_iso: str


_HITL_SORT_COLUMNS = {
    "asked_at": "asked_at",
    "answered_at": "answered_at",
    "updated_at": "updated_at",
    "status": "answered",
    "question": "question",
    "session_id": "session_id",
    "kind": "kind",
    "wait_ms": "wait_ms",
}


def build_hitl_queue_query(
    *,
    scope: str | None = None,
    session_id: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    q: str | None = None,
    agent: str | None = None,
    requested_by: str | None = None,
    answered_by: str | None = None,
    min_wait_ms: float | None = None,
    sort: str = "asked_at",
    order: str = "desc",
    placeholder: str = "?",
    now: datetime | None = None,
) -> HitlQueueQuery:
    """Builds the HITL ledger filter/args/sort for either SQL dialect."""
    moment = now or datetime.now(UTC)
    now_iso = _iso(moment)
    where: list[str] = []
    args: list[Any] = []
    p = placeholder
    if scope is not None:
        where.append(f"scope = {p}")
        args.append(scope)
    if session_id is not None:
        where.append(f"session_id = {p}")
        args.append(session_id)
    if status == "answered":
        where.append("answered = 1")
    elif status == "waiting":
        where.append(f"answered = 0 AND (expires_at = '' OR expires_at > {p})")
        args.append(now_iso)
    elif status == "expired":
        where.append(f"answered = 0 AND expires_at != '' AND expires_at <= {p}")
        args.append(now_iso)
    if kind is not None:
        where.append(f"kind = {p}")
        args.append(kind)
    if agent is not None:
        where.append(f"asked_agent = {p}")
        args.append(agent)
    if requested_by is not None:
        where.append(f"requested_by = {p}")
        args.append(requested_by)
    if answered_by is not None:
        where.append(f"answered_by = {p}")
        args.append(answered_by)
    if min_wait_ms is not None:
        cutoff = _iso(moment - timedelta(milliseconds=min_wait_ms))
        where.append(
            f"((answered = 1 AND COALESCE(wait_ms, 0) >= {p}) OR "
            f"(answered = 0 AND asked_at != '' AND asked_at <= {p}))"
        )
        args.extend([min_wait_ms, cutoff])
    if q:
        pattern = like(q)
        where.append(
            "("
            f"question LIKE {p} ESCAPE '!' OR resolution LIKE {p} ESCAPE '!' OR "
            f"question_id LIKE {p} ESCAPE '!' OR session_id LIKE {p} ESCAPE '!' OR "
            f"kind LIKE {p} ESCAPE '!' OR asked_agent LIKE {p} ESCAPE '!' OR "
            f"requested_by LIKE {p} ESCAPE '!' OR answered_by LIKE {p} ESCAPE '!' OR "
            f"asked_in_run_id LIKE {p} ESCAPE '!' OR answered_in_run_id LIKE {p} ESCAPE '!'"
            ")"
        )
        args.extend([pattern] * 10)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    sort_col = _HITL_SORT_COLUMNS.get(sort, "asked_at")
    direction = "ASC" if order.lower() == "asc" else "DESC"
    return HitlQueueQuery(where_sql, tuple(args), sort_col, direction, now_iso)


def hitl_stats_sql(where_sql: str, *, placeholder: str = "?") -> str:
    """Aggregate counts SQL shared by SQLite and Postgres (two now params)."""
    p = placeholder
    return (
        "SELECT COUNT(*), "
        "COALESCE(SUM(CASE WHEN answered = 0 AND "
        f"(expires_at = '' OR expires_at > {p}) THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN answered = 1 THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN answered = 0 AND expires_at != '' "
        f"AND expires_at <= {p} THEN 1 ELSE 0 END), 0), "
        "COUNT(DISTINCT session_id), "
        "AVG(CASE WHEN answered = 1 THEN wait_ms END) "
        f"FROM hitl_questions{where_sql}"
    )


def hitl_queue_payload(
    rows: Sequence[Sequence[Any]],
    stats_row: Sequence[Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Decodes projected rows + aggregate stats into the HITL response."""
    moment = now or datetime.now(UTC)
    items = [
        decode_hitl_row(dict(zip(HITL_COLUMNS, row, strict=False)), now=moment)
        for row in rows
    ]
    return {
        "items": items,
        "total": int(stats_row[0] or 0),
        "stats": {
            "total": int(stats_row[0] or 0),
            "waiting": int(stats_row[1] or 0),
            "answered": int(stats_row[2] or 0),
            "expired": int(stats_row[3] or 0),
            "sessions": int(stats_row[4] or 0),
            "avg_wait_ms": (
                round(float(stats_row[5]), 1) if stats_row[5] is not None else None
            ),
        },
    }


__all__ = [
    "HITL_COLUMNS",
    "HitlQueueQuery",
    "build_hitl_queue_query",
    "decode_hitl_row",
    "hitl_queue_payload",
    "hitl_stats_sql",
    "hitl_patch_for_run",
    "hitl_row_for_update",
    "merge_hitl_row",
    "parse_iso",
]
