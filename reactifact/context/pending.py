"""HITL questions and outbox actions stored in the Context (§42, §60)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from ..artifacts import Artifact
from ..interrupt import (
    PendingAction,
    PendingQuestion,
    QuestionKind,
    answer_payload,
    schema_json,
)

if TYPE_CHECKING:
    from .context import Context


def interrupt(
    context: Context,
    question: str,
    kind: str = QuestionKind.GENERAL,
    notes: dict[str, object] | None = None,
    schema: dict[str, Any] | type | None = None,
) -> Artifact[PendingQuestion]:
    return context.create(
        PendingQuestion(
            question=question,
            kind=kind,
            notes=notes or {},
            resolution_schema=schema_json(schema),
        )
    )


def pending_questions(context: Context) -> list[Artifact[PendingQuestion]]:
    return [
        artifact
        for artifact in context.list_artifacts(PendingQuestion)
        if not artifact.data.answered
    ]


def has_pending_question(context: Context) -> bool:
    return bool(pending_questions(context))


def latest_pending_question(
    context: Context,
) -> Artifact[PendingQuestion] | None:
    questions = pending_questions(context)
    if not questions:
        return None
    return max(questions, key=lambda artifact: artifact.created_at)


def resume(
    context: Context, question_id: str, answer: Any
) -> Artifact[PendingQuestion] | None:
    artifact = context.get(question_id)
    if artifact is None or not isinstance(artifact.data, PendingQuestion):
        return None
    text, data = answer_payload(answer)
    updated = artifact.data.model_copy(
        update={
            "answered": True,
            "resolution": text,
            "resolution_data": data,
            "resolved_at": datetime.now(UTC),
        }
    )
    result = context.update(question_id, updated)
    if result is not None:
        context.note_question_resumed(question_id)
    return result


def pending_actions(context: Context) -> list[Artifact[PendingAction]]:
    return [
        artifact
        for artifact in context.list_artifacts(PendingAction)
        if artifact.data.status == "pending"
    ]


def _merged_receipt(
    artifact: Artifact[PendingAction],
    receipt: dict[str, Any] | None,
) -> dict[str, Any] | None:
    return receipt if receipt is not None else artifact.data.receipt


def mark_dispatched(
    context: Context,
    action_id: str,
    *,
    receipt: dict[str, Any] | None = None,
) -> Artifact[PendingAction] | None:
    artifact = context.get(action_id)
    if artifact is None or not isinstance(artifact.data, PendingAction):
        return None
    updated = artifact.data.model_copy(
        update={
            "status": "dispatched",
            "dispatched_at": datetime.now(UTC),
            "error": None,
            "receipt": _merged_receipt(artifact, receipt),
        }
    )
    return context.update(action_id, updated)


def mark_failed(
    context: Context,
    action_id: str,
    error: str | None = None,
    *,
    receipt: dict[str, Any] | None = None,
) -> Artifact[PendingAction] | None:
    artifact = context.get(action_id)
    if artifact is None or not isinstance(artifact.data, PendingAction):
        return None
    updated = artifact.data.model_copy(
        update={
            "status": "failed",
            "error": error,
            "attempts": artifact.data.attempts + 1,
            "receipt": _merged_receipt(artifact, receipt),
        }
    )
    return context.update(action_id, updated)


def mark_unknown(
    context: Context,
    action_id: str,
    error: str | None = None,
    *,
    receipt: dict[str, Any] | None = None,
) -> Artifact[PendingAction] | None:
    """Record an uncertain external outcome; the action is not auto-retried."""
    artifact = context.get(action_id)
    if artifact is None or not isinstance(artifact.data, PendingAction):
        return None
    updated = artifact.data.model_copy(
        update={
            "status": "unknown",
            "error": error,
            "attempts": artifact.data.attempts + 1,
            "receipt": _merged_receipt(artifact, receipt),
        }
    )
    return context.update(action_id, updated)


def retry_action(context: Context, action_id: str) -> Artifact[PendingAction] | None:
    artifact = context.get(action_id)
    if artifact is None or not isinstance(artifact.data, PendingAction):
        return None
    if artifact.data.status == "unknown":
        raise ValueError(
            f"action {action_id!r} has an unknown external outcome; reconcile it "
            "with resolve_action() instead of retrying blindly"
        )
    updated = artifact.data.model_copy(
        update={"status": "pending", "error": None, "attempts": 0}
    )
    return context.update(action_id, updated)


def resolve_action(
    context: Context,
    action_id: str,
    *,
    status: Literal["dispatched", "failed", "pending"],
    receipt: dict[str, Any] | None = None,
    error: str | None = None,
) -> Artifact[PendingAction] | None:
    """Apply the application's reconciliation to an `unknown` action.

    `status="dispatched"` records a confirmed external effect (with an optional
    provider receipt), `"failed"` records a confirmed non-effect, and
    `"pending"` re-arms the same intent for an explicit retry. The original
    `idempotency_key` is never rewritten.
    """
    artifact = context.get(action_id)
    if artifact is None or not isinstance(artifact.data, PendingAction):
        return None
    if artifact.data.status != "unknown":
        raise ValueError(
            f"action {action_id!r} is {artifact.data.status!r}, not 'unknown'"
        )
    merged_receipt = _merged_receipt(artifact, receipt)
    if status == "dispatched":
        updates: dict[str, Any] = {
            "status": "dispatched",
            "dispatched_at": datetime.now(UTC),
            "error": None,
            "receipt": merged_receipt,
        }
    elif status == "failed":
        updates = {
            "status": "failed",
            "error": error if error is not None else artifact.data.error,
            "receipt": merged_receipt,
        }
    elif status == "pending":
        updates = {
            "status": "pending",
            "dispatched_at": None,
            "error": None,
            "attempts": 0,
            "receipt": merged_receipt,
        }
    else:  # pragma: no cover - Literal guard for runtime callers
        raise ValueError(f"unsupported resolution status: {status!r}")
    return context.update(action_id, artifact.data.model_copy(update=updates))


__all__ = [
    "has_pending_question",
    "interrupt",
    "latest_pending_question",
    "mark_dispatched",
    "mark_failed",
    "mark_unknown",
    "pending_actions",
    "pending_questions",
    "resolve_action",
    "resume",
    "retry_action",
]
