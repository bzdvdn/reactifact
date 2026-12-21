"""Dialect-neutral trace row mapping and serialization helpers."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from ..decisions import Decision
from ..tools import ToolRun
from .models import (
    AgentContract,
    AgentSpan,
    ArtifactRef,
    LLMCall,
    OperationRun,
    RelationRef,
    RunTrace,
    StepRun,
    TagAssignment,
)

#: Sort keys the dashboard may request; anything else falls back to started_at.
SORT_COLUMNS = {
    "started_at": "started_at",
    "duration_ms": "duration_ms",
    "outcome": "outcome",
    "session_id": "session_id",
    "scope": "scope",
    "spans": "spans_count",
    "tokens": "(prompt_tokens + completion_tokens)",
    "errors": "error_count",
    "llm_calls": "llm_calls_count",
    "tool_calls": "tool_calls_count",
    "max_span_ms": "max_span_ms",
}


def like(query: str) -> str:
    """Escape a user search into a LIKE pattern (paired with ESCAPE '!')."""
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def iso(value: float | datetime | None) -> str:
    """Normalize a stored timestamp to ISO-8601 for dashboard JSON."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    else:
        moment = datetime.fromtimestamp(value, tz=UTC)
    return moment.isoformat()


def as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.fromtimestamp(float(value), tz=UTC)


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def string_list(value: Any) -> list[str]:
    """Decodes a stored JSON array of ids (SQLite TEXT or Postgres JSONB)."""
    parsed = _json(value)
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if item is not None]


def run_insert_values(
    trace: RunTrace,
    *,
    timestamp: Callable[[datetime], Any],
    jsonify: Callable[[Any], Any] = json.dumps,
) -> tuple[Any, ...]:
    started = trace.started_at or datetime.now(UTC)
    prompt_tokens = sum(call.prompt_tokens for call in trace.llm_calls)
    completion_tokens = sum(call.completion_tokens for call in trace.llm_calls)
    llm_calls_count = len(trace.llm_calls)
    tool_calls_count = sum(len(span.tools) for span in trace.spans)
    error_count = sum(1 for span in trace.spans if span.error)
    max_span_ms = max((span.latency_ms for span in trace.spans), default=0.0)
    return (
        trace.id,
        trace.session_id,
        trace.scope,
        trace.parent_run_id,
        trace.branch,
        jsonify(trace.metadata),
        timestamp(started),
        trace.duration_ms,
        trace.outcome,
        prompt_tokens,
        completion_tokens,
        1 if trace.trace_truncated else 0,
        jsonify([decision.model_dump(mode="json") for decision in trace.decisions]),
        trace.invocation_id,
        trace.invocation_scope,
        trace.idempotency_key,
        trace.resumed_question_id,
        jsonify(trace.asked_question_ids),
        jsonify(trace.resumed_question_ids),
        llm_calls_count,
        tool_calls_count,
        error_count,
        max_span_ms,
    )


def span_insert_values(
    trace_id: str,
    span: AgentSpan,
    *,
    timestamp: Callable[[datetime], Any],
    jsonify: Callable[[Any], Any],
) -> tuple[Any, ...]:
    started = span.started_at
    return (
        trace_id,
        span.agent,
        span.event_type,
        span.event_artifact_type,
        span.latency_ms,
        span.error,
        timestamp(started) if started is not None else None,
        jsonify([read.model_dump(mode="json") for read in span.reads]),
        jsonify([write.model_dump(mode="json") for write in span.writes]),
        jsonify([rel.model_dump(mode="json") for rel in span.relations]),
        jsonify([call.model_dump(mode="json") for call in span.llm_calls]),
        jsonify([run.model_dump(mode="json") for run in span.produces]),
        jsonify([tool.model_dump(mode="json") for tool in span.tools]),
        span.event_artifact_id,
        jsonify(span.contract.model_dump(mode="json")),
        jsonify([op.model_dump(mode="json") for op in span.operations]),
        span.stage,
    )


def span_from_row(row: Sequence[Any]) -> AgentSpan:
    return AgentSpan(
        agent=row[0],
        event_type=row[1],
        event_artifact_type=row[2],
        latency_ms=row[3],
        error=row[4],
        started_at=as_datetime(row[5]),
        reads=[ArtifactRef(**item) for item in _json(row[6])],
        writes=[ArtifactRef(**item) for item in _json(row[7])],
        relations=[RelationRef(**item) for item in _json(row[8])],
        llm_calls=[LLMCall(**item) for item in _json(row[9])],
        produces=[StepRun(**item) for item in _json(row[10])],
        tools=[ToolRun(**item) for item in _json(row[11])],
        event_artifact_id=row[12],
        contract=AgentContract(**_json(row[13])),
        operations=[OperationRun(**item) for item in _json(row[14])],
        stage=str(row[15] or "") if len(row) > 15 else "",
    )


def artifact_occurrences(
    artifact_id: str,
    spans: Sequence[Sequence[Any]],
) -> list[dict[str, Any]]:
    """Build occurrences of one artifact across a run's span rows.

    Each span row is ``(agent, reads, writes, relations,
    event_artifact_id, event_artifact_type)`` with JSON/JSONB fields decoded
    by ``_json``. The result is ordered by span then event/read/write/relation.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def add(entry: dict[str, Any]) -> None:
        key = (
            entry.get("role"),
            entry.get("op_type"),
            entry.get("version"),
            entry.get("agent"),
            entry.get("target_id") or "",
            entry.get("source_id") or "",
            entry.get("relation") or "",
            entry.get("data_type") or "",
        )
        if key in seen:
            return
        seen.add(key)
        out.append(entry)

    for index, row in enumerate(spans):
        agent = str(row[0] or "")
        reads = _json(row[1]) if len(row) > 1 else []
        writes = _json(row[2]) if len(row) > 2 else []
        relations = _json(row[3]) if len(row) > 3 else []
        event_id = str(row[4] or "") if len(row) > 4 else ""
        event_type = str(row[5] or "") if len(row) > 5 else ""
        if event_id == artifact_id:
            add(
                {
                    "role": "event",
                    "op_type": "trigger",
                    "version": 0,
                    "agent": agent,
                    "data_type": event_type,
                    "span_index": index,
                }
            )
        for role, refs in (("read", reads), ("write", writes)):
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if (
                    not isinstance(ref, dict)
                    or str(ref.get("artifact_id")) != artifact_id
                ):
                    continue
                entry = {
                    "role": role,
                    "op_type": str(ref.get("op_type") or ""),
                    "version": int(ref.get("version") or 0),
                    "agent": agent,
                    "data_type": str(ref.get("data_type") or ""),
                    "span_index": index,
                }
                if ref.get("data") is not None:
                    entry["data"] = ref.get("data")
                add(entry)
        if not isinstance(relations, list):
            continue
        for rel in relations:
            if not isinstance(rel, dict):
                continue
            if str(rel.get("source_id")) == artifact_id:
                add(
                    {
                        "role": "relation_source",
                        "op_type": str(rel.get("relation") or ""),
                        "version": 0,
                        "agent": agent,
                        "data_type": str(rel.get("source_type") or ""),
                        "target_id": str(rel.get("target_id") or ""),
                        "target_type": str(rel.get("target_type") or ""),
                        "span_index": index,
                    }
                )
            if str(rel.get("target_id")) == artifact_id:
                add(
                    {
                        "role": "relation_target",
                        "op_type": str(rel.get("relation") or ""),
                        "version": 0,
                        "agent": agent,
                        "data_type": str(rel.get("target_type") or ""),
                        "source_id": str(rel.get("source_id") or ""),
                        "source_type": str(rel.get("source_type") or ""),
                        "span_index": index,
                    }
                )
    return out


def tag_assignment_from_row(row: Sequence[Any]) -> TagAssignment:
    created_at = as_datetime(row[3])
    updated_at = as_datetime(row[4])
    assert created_at is not None and updated_at is not None
    return TagAssignment(
        tag=row[0],
        note=row[1],
        color=row[2],
        created_at=created_at,
        updated_at=updated_at,
    )


def decisions_from_value(value: Any) -> list[Decision]:
    return [Decision(**item) for item in _json(value or [])]


__all__ = [
    "SORT_COLUMNS",
    "artifact_occurrences",
    "as_datetime",
    "decisions_from_value",
    "iso",
    "like",
    "run_insert_values",
    "span_from_row",
    "span_insert_values",
    "string_list",
    "tag_assignment_from_row",
]
