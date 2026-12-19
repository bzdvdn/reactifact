"""Chat/session timeline built from stored run traces.

A chat session is a sequence of independent runs: each user message or HITL
answer starts a new `RunTrace`. This module projects those runs into one linked
transcript without changing the run/audit model: runs keep their own ids, while
HITL ids (`asked_question_ids` / `resumed_question_ids`) and artifact
references inside spans connect questions to the run that asked them and the
run that resumed them. Legacy traces without those explicit fields are linked
heuristically through `PendingQuestion` / provenance data, but never reassign
a question's answer to a later unrelated read.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .models import ArtifactRef, RelationRef, RunTrace


@dataclass
class _Ref:
    artifact_id: str
    version: int
    op_type: str
    data_type: str
    raw_data: str | None
    parsed: dict[str, Any]

    def card(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "version": self.version,
            "op_type": self.op_type,
            "data_type": self.data_type,
            "data": self.raw_data,
        }


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return moment.isoformat()
    return str(value)


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _simple_type(name: str) -> str:
    return str(name or "").rsplit(".", 1)[-1].lower()


def _is_question(ref: _Ref) -> bool:
    if ref.data_type == "PendingQuestion":
        return True
    if ref.artifact_id.startswith("pendingquestion:"):
        return True
    parsed = ref.parsed
    return (
        isinstance(parsed.get("question"), str)
        and "answered" in parsed
        and "resolution" in parsed
    )


def _is_human_answer(ref: _Ref) -> bool:
    return ref.artifact_id.startswith("human:")


def _looks_like_user_message(ref: _Ref, session_id: str) -> bool:
    if _is_question(ref) or _is_human_answer(ref):
        return False
    low = _simple_type(ref.data_type)
    if not isinstance(ref.parsed.get("text"), str):
        return False
    if (
        low
        in {
            "usermsg",
            "usermessage",
            "userquery",
            "userquestion",
            "userinput",
            "askrequest",
        }
        or "user" in low
    ):
        return True
    return bool(
        session_id
        and ref.parsed.get("session_id") == session_id
        and "reply" not in low
        and "response" not in low
    )


def _looks_like_assistant_message(ref: _Ref) -> bool:
    if _is_question(ref) or _is_human_answer(ref):
        return False
    low = _simple_type(ref.data_type)
    if not isinstance(ref.parsed.get("text"), str):
        return False
    return (
        ref.artifact_id.startswith(("reply:", "chatreply:"))
        or "reply" in low
        or low.endswith("response")
    )


def _human_answer_text(parsed: Mapping[str, Any]) -> str:
    resolution = parsed.get("resolution_data")
    if isinstance(resolution, Mapping):
        approved = resolution.get("approved")
        if isinstance(approved, bool):
            return "yes" if approved else "no"
        for key in ("text", "answer", "value", "note"):
            value = resolution.get(key)
            if isinstance(value, str):
                return value
    for key in ("text", "answer", "value", "note", "resolution"):
        value = parsed.get(key)
        if isinstance(value, str):
            return value
    return json.dumps(dict(parsed), ensure_ascii=False, sort_keys=True)


def _message_text(ref: _Ref) -> str:
    value = ref.parsed.get("text")
    if isinstance(value, str):
        return value
    reply = ref.parsed.get("reply")
    return reply if isinstance(reply, str) else ""


def _new_question(qid: str) -> dict[str, Any]:
    return {
        "id": qid,
        "question": "",
        "kind": "",
        "notes": {},
        "resolution_schema": None,
        "answered": False,
        "resolution": None,
        "resolution_data": None,
        "resolved_at": None,
        "asked_in_run_id": "",
        "answered_in_run_id": "",
        "answer_artifact_id": "",
    }


def _update_question(state: dict[str, Any], parsed: Mapping[str, Any]) -> None:
    question = parsed.get("question")
    if isinstance(question, str) and question:
        state["question"] = question
    kind = parsed.get("kind")
    if isinstance(kind, str):
        state["kind"] = kind
    notes = parsed.get("notes")
    if isinstance(notes, Mapping):
        state["notes"] = dict(notes)
    if "resolution_schema" in parsed:
        schema = parsed.get("resolution_schema")
        state["resolution_schema"] = (
            dict(schema) if isinstance(schema, Mapping) else None
        )
    state["answered"] = bool(parsed.get("answered", state["answered"]))
    if "resolution" in parsed:
        resolution = parsed.get("resolution")
        state["resolution"] = resolution if isinstance(resolution, str) else None
    if "resolution_data" in parsed:
        data = parsed.get("resolution_data")
        state["resolution_data"] = dict(data) if isinstance(data, Mapping) else None
    if "resolved_at" in parsed:
        state["resolved_at"] = (
            _iso(parsed.get("resolved_at")) if parsed.get("resolved_at") else None
        )


def _make_ref(ref: ArtifactRef) -> _Ref:
    return _Ref(
        artifact_id=ref.artifact_id,
        version=ref.version,
        op_type=ref.op_type,
        data_type=ref.data_type,
        raw_data=ref.data,
        parsed=_parse_json(ref.data),
    )


def _dedupe_refs(refs: Sequence[_Ref]) -> list[_Ref]:
    seen: set[tuple[str, int, str, str]] = set()
    out: list[_Ref] = []
    for ref in refs:
        key = (ref.artifact_id, ref.version, ref.op_type, ref.data_type)
        if key in seen:
            continue
        seen.add(key)
        out.append(ref)
    return out


def _message_card(ref: _Ref) -> dict[str, Any]:
    card = ref.card()
    card["text"] = _message_text(ref)
    return card


def _question_card(state: Mapping[str, Any], *, role: str) -> dict[str, Any]:
    card = dict(state)
    card["role"] = role
    card["status"] = "answered" if state.get("answered") else "waiting"
    return card


def _span_card(span: Any) -> dict[str, Any]:
    agent = str(span.agent or "")
    return {
        "agent": agent,
        "stage": span.stage,
        "event_type": span.event_type,
        "event_artifact_type": span.event_artifact_type,
        "event_artifact_id": span.event_artifact_id,
        "latency_ms": span.latency_ms,
        "started_at": _iso(span.started_at),
        "error": span.error,
        "human_bridge": ":human:" in agent,
        "produces": [step.name for step in span.produces],
        "llm_calls": len(span.llm_calls),
        "tools": len(span.tools),
        "operations": len(span.operations),
        "reads": len(span.reads),
        "writes": len(span.writes),
    }


def _explicit_ids(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        value = str(value or "")
        if value and value not in out:
            out.append(value)
    return out


def _trace_resumed_ids(
    trace: RunTrace,
    writes: Sequence[_Ref],
    reads: Sequence[_Ref],
    relations: Sequence[RelationRef],
    questions: Mapping[str, Mapping[str, Any]],
) -> tuple[list[str], list[str]]:
    """Returns `(explicit_or_artifact_ids, legacy_read_ids)` for this run."""
    ids: list[str] = []
    legacy: list[str] = []

    def add(target: list[str], qid: str) -> None:
        if qid and qid not in target:
            target.append(qid)

    for qid in trace.resumed_question_ids:
        add(ids, qid)
    if trace.resumed_question_id:
        add(ids, trace.resumed_question_id)
    for write in writes:
        if _is_human_answer(write):
            add(ids, write.artifact_id[6:])
    for relation in relations:
        if relation.source_id.startswith("human:"):
            add(ids, relation.target_id or relation.source_id[6:])
    if ids:
        return ids, legacy
    # Legacy traces predate the explicit fields: only the first run that reads
    # an answered PendingQuestion asked by an earlier run owns the answer link.
    written_questions = {
        ref.artifact_id
        for ref in writes
        if _is_question(ref) and ref.op_type in ("create", "")
    }
    for read in reads:
        if not _is_question(read) or read.artifact_id in written_questions:
            continue
        state = questions.get(read.artifact_id)
        if (
            state is not None
            and state.get("asked_in_run_id")
            and not state.get("answered_in_run_id")
            and bool(read.parsed.get("answered"))
        ):
            add(legacy, read.artifact_id)
    return ids, legacy


def _dedupe_message_cards(refs: Sequence[_Ref]) -> list[dict[str, Any]]:
    seen: set[tuple[str, int]] = set()
    out: list[dict[str, Any]] = []
    for ref in refs:
        key = (ref.artifact_id, ref.version)
        if key in seen:
            continue
        seen.add(key)
        out.append(_message_card(ref))
    return out


def build_session_timeline(
    session_id: str,
    traces: Sequence[RunTrace],
) -> dict[str, Any]:
    """Projects a session's stored runs into a linked HITL-aware timeline."""
    ordered = sorted(
        traces,
        key=lambda trace: (
            trace.started_at.timestamp()
            if trace.started_at.tzinfo is not None
            else trace.started_at.replace(tzinfo=UTC).timestamp(),
            trace.id,
        ),
    )
    questions: dict[str, dict[str, Any]] = {}
    question_versions: dict[str, int] = {}
    runs: list[dict[str, Any]] = []

    for trace in ordered:
        reads_raw: list[ArtifactRef] = []
        writes_raw: list[ArtifactRef] = []
        relations: list[RelationRef] = []
        triggers: list[tuple[str, str]] = []
        for span in trace.spans:
            reads_raw.extend(span.reads)
            writes_raw.extend(span.writes)
            relations.extend(span.relations)
            if span.event_artifact_id and span.event_artifact_type:
                triggers.append((span.event_artifact_id, span.event_artifact_type))
        reads = _dedupe_refs([_make_ref(ref) for ref in reads_raw])
        writes = _dedupe_refs([_make_ref(ref) for ref in writes_raw])
        known_ids = {ref.artifact_id for ref in (*reads, *writes)}
        for artifact_id, data_type in triggers:
            if artifact_id in known_ids:
                continue
            synthetic = ArtifactRef(
                artifact_id=artifact_id,
                version=0,
                op_type="trigger",
                data_type=data_type,
                data=None,
            )
            known_ids.add(artifact_id)
            ref = _make_ref(synthetic)
            if ref.parsed:
                reads.append(ref)

        all_refs = _dedupe_refs([*writes, *reads])
        explicit_asked = _explicit_ids(trace.asked_question_ids)
        explicit_resumed = _explicit_ids(trace.resumed_question_ids)
        if (
            trace.resumed_question_id
            and trace.resumed_question_id not in explicit_resumed
        ):
            explicit_resumed.append(trace.resumed_question_id)

        # Update the session's question registry in chronological order.
        question_write_ids: list[str] = []
        for ref in sorted(all_refs, key=lambda item: item.version):
            if not _is_question(ref):
                continue
            qid = ref.artifact_id
            state = questions.setdefault(qid, _new_question(qid))
            if ref.version >= question_versions.get(qid, -1):
                _update_question(state, ref.parsed)
                question_versions[qid] = ref.version
            if qid in explicit_asked:
                continue
            if ref in writes and qid not in question_write_ids:
                question_write_ids.append(qid)
                if ref.op_type in ("create", "") and not state["asked_in_run_id"]:
                    state["asked_in_run_id"] = trace.id

        asked_ids = explicit_asked or list(question_write_ids)
        for qid in asked_ids:
            state = questions.setdefault(qid, _new_question(qid))
            if not state["asked_in_run_id"]:
                state["asked_in_run_id"] = trace.id

        resumed_ids, legacy_ids = _trace_resumed_ids(
            trace, writes, reads, relations, questions
        )
        # A legacy read-derived answer link only belongs to this run when no
        # explicit resumed marker was recorded.
        if legacy_ids:
            resumed_ids = legacy_ids
        for qid in explicit_resumed:
            if qid not in resumed_ids:
                resumed_ids.append(qid)

        answers: list[dict[str, Any]] = []
        for ref in writes:
            if not _is_human_answer(ref):
                continue
            qid = ref.artifact_id[6:]
            if qid not in resumed_ids:
                resumed_ids.append(qid)
            state = questions.setdefault(qid, _new_question(qid))
            state["answered"] = True
            state["answer_artifact_id"] = ref.artifact_id
            card = ref.card()
            card["question_id"] = qid
            card["text"] = _human_answer_text(ref.parsed)
            if not state.get("resolution"):
                state["resolution"] = card["text"]
            answers.append(card)

        for qid in resumed_ids:
            state = questions.setdefault(qid, _new_question(qid))
            if qid in explicit_resumed or qid in legacy_ids:
                state["answered"] = True
            if state.get("answered") and not state["answered_in_run_id"]:
                state["answered_in_run_id"] = trace.id

        asked_cards: list[dict[str, Any]] = []
        for qid in asked_ids:
            state = questions[qid]
            if state["asked_in_run_id"] == trace.id:
                asked_cards.append(_question_card(state, role="asked"))
        resumed_cards: list[dict[str, Any]] = []
        seen_cards = {card["id"] for card in asked_cards}
        for qid in resumed_ids:
            if qid in seen_cards:
                continue
            state = questions[qid]
            card = _question_card(state, role="resumed")
            if card["status"] != "answered" and answers:
                card["answered"] = True
                card["status"] = "answered"
            if card["answered"] and not card.get("answered_in_run_id"):
                card["answered_in_run_id"] = trace.id
            resumed_cards.append(card)
        run_questions = [*asked_cards, *resumed_cards]

        # New user messages are writes or the artifact that triggered this run;
        # historical reads of old messages are not echoed into later runs.
        trigger_ids = {artifact_id for artifact_id, _ in triggers}
        user_refs: list[_Ref] = []
        for ref in all_refs:
            if ref not in writes and ref.artifact_id not in trigger_ids:
                continue
            if _looks_like_user_message(ref, session_id):
                user_refs.append(ref)
        user_messages = _dedupe_message_cards(user_refs)
        assistant_messages = _dedupe_message_cards(
            [
                ref
                for ref in all_refs
                if ref in writes and _looks_like_assistant_message(ref)
            ]
        )

        spans = [_span_card(span) for span in trace.spans]
        runs.append(
            {
                "run_id": trace.id,
                "session_id": trace.session_id,
                "resumed_question_id": trace.resumed_question_id
                or (resumed_ids[0] if resumed_ids else ""),
                "resumed_question_ids": list(resumed_ids),
                "asked_question_ids": list(asked_ids),
                "parent_run_id": trace.parent_run_id,
                "branch": trace.branch,
                "scope": trace.scope,
                "outcome": trace.outcome,
                "started_at": _iso(trace.started_at),
                "duration_ms": trace.duration_ms,
                "metadata": dict(trace.metadata),
                "invocation_id": trace.invocation_id,
                "user_messages": user_messages,
                "assistant_messages": assistant_messages,
                "questions": run_questions,
                "answers": answers,
                "writes": [ref.card() for ref in writes],
                "reads": [ref.card() for ref in reads],
                "relations": [
                    relation.model_dump(mode="json") for relation in relations
                ],
                "spans": spans,
                "stats": {
                    "spans": len(spans),
                    "llm_calls": sum(len(span.llm_calls) for span in trace.spans),
                    "tools": sum(len(span.tools) for span in trace.spans),
                    "operations": sum(len(span.operations) for span in trace.spans),
                    "errors": sum(1 for span in trace.spans if span.error),
                },
            }
        )

    collected_questions = []
    for state in questions.values():
        card = dict(state)
        card["status"] = "answered" if state["answered"] else "waiting"
        collected_questions.append(card)
    return {
        "session_id": session_id,
        "total_runs": len(ordered),
        "runs": runs,
        "questions": collected_questions,
        "first_at": _iso(ordered[0].started_at) if ordered else "",
        "last_at": _iso(ordered[-1].started_at) if ordered else "",
    }


__all__ = ["build_session_timeline"]
