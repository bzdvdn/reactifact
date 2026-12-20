"""Configurable trace-table columns: pull a field out of a run's artifacts.

A `TraceColumn` names a column for the traces table and where its value comes
from: which agent's span, which artifact type, reads or writes, and a dotted
path into the artifact's data. A list step takes its first element unless an
explicit index is given, so `sources.title` means `sources[0].title`.

    TraceColumn(label="Q", agent="start", type=Question, field="query")
    TraceColumn(label="Answer", agent="normalize",
                type=FinalResponse, field="answer")
    TraceColumn(label="Top source", agent="search", type=Evidence,
                field="sources.title")

Extraction runs over the artifact JSON persisted with each span. That JSON is
clipped by `TraceLimits(max_data_chars=...)` (default 1500 chars); a value cut
off mid-JSON cannot be parsed and falls back to the column's `default`.

High-level chat tables can use `chat_columns()`: `user_message`,
`assistant_message`, `hitl_question` and `hitl_answer` are derived from the
session timeline (`build_session_timeline`) instead of hand-picked artifact
filters.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from typing import Any, Literal

from .models import AgentSpan, ArtifactRef, RelationRef, RunTrace

#: Which side of a span to read the artifact from.
Direction = Literal["read", "write", "any"]

#: How far to look for the artifact: this run alone, the session up to this
#: row, or the run related through an HITL link (see `follow`).
Scope = Literal["run", "session", "related_run"]

#: Relation-aware scope. `resumed_question` follows an answer run back to the
#: ask run that created its `PendingQuestion`; `answered_question` follows an ask
#: run forward to the run that resumed/answered it.
Follow = Literal["resumed_question", "answered_question"]

#: Where the value comes from: artifact refs in spans, or the session timeline.
ColumnSource = Literal["artifact", "timeline"]

#: Built-in timeline-backed chat columns.
CHAT_COLUMN_KEYS = (
    "user_message",
    "assistant_message",
    "hitl_question",
    "hitl_answer",
)
_CHAT_LABELS = {
    "user_message": "User message",
    "assistant_message": "Assistant message",
    "hitl_question": "HITL question",
    "hitl_answer": "HITL answer",
}


@dataclass(frozen=True)
class TraceColumn:
    """One configurable column in the traces table.

    `agent` / `agents` / `exclude_agents` narrow which spans are considered
    (`agent` is the single-agent legacy alias; include sets are merged).
    `type` narrows the artifact type; `direction` picks reads, writes or either;
    `index` selects among the matches (default: the last one); `field` is a
    dotted path into that artifact's JSON data (empty = the whole object).

    `scope="session"` looks across every run of the row's session *up to and
    including* the row (chronological), while `scope="related_run"` with
    `follow="resumed_question"` looks at the ask run linked to this HITL answer
    run (falling back to the row's own run when there is no related run).

    `event_artifact=True` restricts candidates to the artifact that triggered
    the span (`span.event_artifact_id`), avoiding historical artifacts read by
    memory or other helper nodes. `event_artifact_id` is populated by the trace
    stores.

    `op_types=` restricts artifact operations (for example
    `("create", "update")`); by default `delete` refs are ignored, and empty
    write payloads do not overwrite a previous value.

    `source="timeline"` resolves `field` from the session timeline instead of
    artifact refs; `chat_columns()` builds the common chat presets.
    """

    label: str
    field: str
    agent: str | None = None
    type: str | type | None = None
    direction: Direction = "any"
    index: int = -1
    scope: Scope = "run"
    default: str = "—"
    agents: tuple[str, ...] = ()
    exclude_agents: tuple[str, ...] = ()
    event_artifact: bool = False
    op_types: tuple[str, ...] | None = None
    follow: Follow | None = None
    source: ColumnSource = "artifact"

    def type_name(self) -> str | None:
        if self.type is None:
            return None
        return getattr(self.type, "__name__", str(self.type))

    def included_agents(self) -> set[str]:
        include = set(self.agents)
        if self.agent is not None:
            include.add(self.agent)
        return include

    def effective_follow(self) -> Follow | None:
        if self.follow is not None:
            return self.follow
        return "resumed_question" if self.scope == "related_run" else None


@dataclass(frozen=True)
class SpanArtifacts:
    """The minimum a column needs off a span: agent + refs + trigger id."""

    agent: str
    reads: list[ArtifactRef] = dataclass_field(default_factory=list)
    writes: list[ArtifactRef] = dataclass_field(default_factory=list)
    event_artifact_id: str = ""
    event_artifact_type: str = ""
    relations: list[RelationRef] = dataclass_field(default_factory=list)


@dataclass(frozen=True)
class ColumnRun:
    """Lightweight run metadata used to resolve related/timeline columns."""

    id: str
    session_id: str = ""
    started_at: datetime | None = None
    outcome: str = "completed"
    asked_question_ids: tuple[str, ...] = ()
    resumed_question_ids: tuple[str, ...] = ()


def _has_data(ref: ArtifactRef) -> bool:
    return bool(ref.data and ref.data.strip())


def _ref_allowed(ref: ArtifactRef, column: TraceColumn, *, is_write: bool) -> bool:
    if ref.op_type == "delete":
        return False
    if column.op_types is not None and ref.op_type not in column.op_types:
        return False
    return not (is_write and not _has_data(ref))


def _candidates(
    spans: Sequence[SpanArtifacts], column: TraceColumn
) -> list[ArtifactRef]:
    """Artifacts across `spans` matching the column's filters."""
    want = column.type_name()
    include = column.included_agents()
    excluded = set(column.exclude_agents)
    found: list[ArtifactRef] = []
    seen: set[tuple[str, int, str | None]] = set()
    for span in spans:
        if include and span.agent not in include:
            continue
        if span.agent in excluded:
            continue
        # `Runtime._collect_reads` records the triggering artifact first, then
        # the other inputs — so the trigger (the newest artifact of the run) is
        # first. Reverse reads so it comes *last*, making the default
        # `index=-1` mean "most recent" across reads and writes alike.
        reads = list(reversed(span.reads))
        if column.direction == "write":
            pairs = [(ref, True) for ref in span.writes]
        elif column.direction == "read":
            pairs = [(ref, False) for ref in reads]
        else:
            pairs = [(ref, False) for ref in reads]
            pairs.extend((ref, True) for ref in span.writes)
        for ref, is_write in pairs:
            if column.event_artifact and (
                not span.event_artifact_id or ref.artifact_id != span.event_artifact_id
            ):
                continue
            if want is not None and ref.data_type != want:
                continue
            if not _ref_allowed(ref, column, is_write=is_write):
                continue
            key = (ref.artifact_id, ref.version, ref.data)
            if key in seen:
                continue
            seen.add(key)
            found.append(ref)
    return found


def _walk(value: Any, parts: Sequence[str]) -> Any:
    """Descends `value` along `parts`; a list step takes element 0 by default."""
    for part in parts:
        if value is None:
            return None
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, (list, tuple)):
            if part.lstrip("-").isdigit():
                index = int(part)
                value = value[index] if -len(value) <= index < len(value) else None
            elif value:
                first = value[0]
                value = first.get(part) if isinstance(first, dict) else None
            else:
                value = None
        else:
            return None
    return value


def _display(value: Any) -> str | None:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _ref_value(ref: ArtifactRef, field: str) -> Any:
    if not ref.data:
        return None
    try:
        parsed = json.loads(ref.data)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return _walk(parsed, field.split(".")) if field else parsed


def _ordered_runs(runs: Sequence[ColumnRun]) -> list[ColumnRun]:
    order = {
        run.id: index
        for index, run in enumerate(
            sorted(
                runs,
                key=lambda item: (
                    item.started_at.timestamp()
                    if item.started_at is not None and item.started_at.tzinfo
                    else (
                        item.started_at.replace(tzinfo=UTC).timestamp()
                        if item.started_at is not None
                        else 0.0
                    ),
                    item.id,
                ),
            )
        )
    }
    return sorted(runs, key=lambda item: order[item.id])


def _question_id(ref: ArtifactRef) -> bool:
    if ref.data_type == "PendingQuestion":
        return True
    return ref.artifact_id.startswith("pendingquestion:")


def _answered_question(ref: ArtifactRef) -> bool:
    if not _question_id(ref) or not ref.data:
        return False
    try:
        parsed = json.loads(ref.data)
    except (ValueError, TypeError):
        return False
    return isinstance(parsed, dict) and bool(parsed.get("answered"))


def related_spans_for_run(
    run_id: str,
    runs: Sequence[ColumnRun],
    spans_by_run: Mapping[str, Sequence[SpanArtifacts]],
    *,
    follow: Follow = "resumed_question",
) -> list[SpanArtifacts] | None:
    """Spans of the run related to `run_id` through an HITL link.

    `resumed_question` follows explicit `resumed_question_ids` from an answer
    run to the run that asked the question (with a conservative legacy fallback
    for the first answered `PendingQuestion` read). `answered_question` follows
    an ask run forward to the run(s) that answered its `asked_question_ids`.
    Returns `None` when no related run exists, letting the column fall back to
    the row's own spans.
    """
    ordered = _ordered_runs(runs)
    ask_by_qid: dict[str, str] = {}
    asked_by_run: dict[str, list[str]] = {}
    for run in ordered:
        for qid in run.asked_question_ids:
            if qid:
                ask_by_qid.setdefault(qid, run.id)
                asked_by_run.setdefault(run.id, []).append(qid)
    for run in ordered:
        for span in spans_by_run.get(run.id, []):
            for ref in span.writes:
                if ref.op_type == "delete":
                    continue
                if _question_id(ref):
                    ask_by_qid.setdefault(ref.artifact_id, run.id)
                    asked_by_run.setdefault(run.id, []).append(ref.artifact_id)
                    break
    if not ask_by_qid:
        return None

    resumed_by_run: dict[str, list[str]] = {}
    answered_claimed: set[str] = set()
    for run in ordered:
        qids = list(run.resumed_question_ids)
        for span in spans_by_run.get(run.id, []):
            if qids:
                break
            for ref in span.reads:
                if not _answered_question(ref):
                    continue
                qid = ref.artifact_id
                ask_id = ask_by_qid.get(qid)
                if ask_id and ask_id != run.id and qid not in answered_claimed:
                    qids.append(qid)
                    answered_claimed.add(qid)
                    break
        if qids:
            resumed_by_run[run.id] = qids
    answer_runs_by_qid: dict[str, list[str]] = {}
    for answer_id, qids in resumed_by_run.items():
        for qid in qids:
            answer_runs_by_qid.setdefault(qid, []).append(answer_id)

    related_by_run: dict[str, list[str]] = {}
    if follow == "resumed_question":
        for run in ordered:
            targets: list[str] = []
            for qid in resumed_by_run.get(run.id, []):
                ask_id = ask_by_qid.get(qid)
                if ask_id and ask_id != run.id and ask_id not in targets:
                    targets.append(ask_id)
            if targets:
                related_by_run[run.id] = targets
    else:
        for run in ordered:
            targets = []
            for qid in asked_by_run.get(run.id, []):
                for answer_id in answer_runs_by_qid.get(qid, []):
                    if answer_id != run.id and answer_id not in targets:
                        targets.append(answer_id)
            if targets:
                related_by_run[run.id] = targets
    target_ids = related_by_run.get(run_id)
    if not target_ids:
        return None
    wanted = set(target_ids)
    out: list[SpanArtifacts] = []
    for run in ordered:
        if run.id in wanted:
            out.extend(spans_by_run.get(run.id, []))
    return out or None


def _pick(items: Sequence[Mapping[str, Any]], key: str, index: int) -> Any:
    if not items:
        return None
    try:
        item = items[index]
    except IndexError:
        return None
    return item.get(key) if isinstance(item, Mapping) else None


def timeline_values_for_run(run: Mapping[str, Any]) -> dict[str, str | None]:
    """Extracts the built-in chat-column values from one timeline run dict."""
    user = _pick(list(run.get("user_messages") or []), "text", -1)
    assistant = _pick(list(run.get("assistant_messages") or []), "text", -1)
    questions = list(run.get("questions") or [])
    question = _pick(questions, "question", -1)
    answers = list(run.get("answers") or [])
    answer = _pick(answers, "text", -1)
    if answer is None and questions:
        latest = questions[-1] if isinstance(questions[-1], Mapping) else {}
        answer = latest.get("resolution")
        if answer is None:
            answer = latest.get("resolution_data")
    return {
        "user_message": _display(user),
        "assistant_message": _display(assistant),
        "hitl_question": _display(question),
        "hitl_answer": _display(answer),
    }


def timeline_values_by_run(
    runs: Sequence[ColumnRun],
    spans_by_run: Mapping[str, Sequence[SpanArtifacts]],
) -> dict[str, dict[str, str | None]]:
    """Builds chat-column values for each run via `build_session_timeline`."""
    if not runs:
        return {}
    from .timeline import build_session_timeline

    by_session: dict[str, list[ColumnRun]] = {}
    for run in runs:
        by_session.setdefault(run.session_id, []).append(run)
    out: dict[str, dict[str, str | None]] = {}
    for session_id, session_runs in by_session.items():
        traces: list[RunTrace] = []
        for run in session_runs:
            spans = [
                AgentSpan(
                    agent=span.agent,
                    event_artifact_type=span.event_artifact_type,
                    event_artifact_id=span.event_artifact_id,
                    reads=list(span.reads),
                    writes=list(span.writes),
                    relations=list(span.relations),
                )
                for span in spans_by_run.get(run.id, [])
            ]
            resumed = list(run.resumed_question_ids)
            traces.append(
                RunTrace(
                    id=run.id,
                    session_id=session_id,
                    started_at=run.started_at or datetime(1970, 1, 1, tzinfo=UTC),
                    duration_ms=0.0,
                    outcome=run.outcome,
                    spans=spans,
                    asked_question_ids=list(run.asked_question_ids),
                    resumed_question_ids=resumed,
                    resumed_question_id=resumed[0] if resumed else "",
                )
            )
        timeline = build_session_timeline(session_id, traces)
        for run_data in timeline["runs"]:
            out[run_data["run_id"]] = timeline_values_for_run(run_data)
    return out


def chat_columns(
    only: Sequence[str] | None = None,
    *,
    labels: Mapping[str, str] | None = None,
) -> list[TraceColumn]:
    """Built-in timeline-backed columns for a chat trace table."""
    keys = tuple(CHAT_COLUMN_KEYS if only is None else only)
    unknown = [key for key in keys if key not in CHAT_COLUMN_KEYS]
    if unknown:
        raise ValueError(
            "unknown chat column(s): "
            + ", ".join(unknown)
            + "; expected one of "
            + ", ".join(CHAT_COLUMN_KEYS)
        )
    custom_labels = labels or {}
    return [
        TraceColumn(
            label=custom_labels.get(key, _CHAT_LABELS[key]),
            field=key,
            source="timeline",
        )
        for key in keys
    ]


def extract_columns(
    spans: Sequence[SpanArtifacts],
    columns: Sequence[TraceColumn],
    *,
    session_spans: Sequence[SpanArtifacts] | None = None,
    related_spans: (
        Sequence[SpanArtifacts] | Mapping[str, Sequence[SpanArtifacts] | None] | None
    ) = None,
    timeline_values: Mapping[str, str | None] | None = None,
) -> dict[str, str]:
    """Resolves every column to a display string for one run.

    `spans` are the run's own spans; `session_spans` (when given) are every span
    of the row's session up to and including it; `related_spans` are the spans
    of the follow-related run (e.g. the ask run for a HITL answer row).
    `timeline_values` supplies `source="timeline"` columns. Best-effort by
    design (a dashboard convenience): a missing artifact, an out-of-range
    index, or JSON clipped by the trace truncation limit yields the column's
    `default` instead of raising.
    """
    out: dict[str, str] = {}
    for column in columns:
        if column.source == "timeline":
            value = (
                timeline_values.get(column.field)
                if timeline_values is not None
                else None
            )
            out[column.label] = value if value is not None else column.default
            continue
        if column.scope == "session":
            source = session_spans if session_spans is not None else spans
        elif column.scope == "related_run":
            if isinstance(related_spans, Mapping):
                related = related_spans.get(column.effective_follow() or "")
            else:
                related = related_spans
            source = related if related is not None else spans
        else:
            source = spans
        refs = _candidates(source, column)
        ref: ArtifactRef | None = None
        if refs:
            try:
                ref = refs[column.index]
            except IndexError:
                ref = None
        value = _ref_value(ref, column.field) if ref is not None else None
        display = _display(value)
        out[column.label] = display if display is not None else column.default
    return out
