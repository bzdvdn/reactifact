"""final_approval stage — the HITL gate (§60)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, TypeAlias

from reactifact import Artifact, Effects, LLMProvider, PendingQuestion, Progress
from reactifact.flow.nodes import BaseNode
from reactifact.interrupt import QuestionKind
from reactifact.recipes import changed_fields

from ...models import ChatReply, Project, UserMsg
from ...services.geometry import ensure_geometry
from ...services.rollback import rollback_target
from ..common import (
    _APPROVE_RE,
    _BUDGET_COMPLAINT,
    _approval_text,
    _downstream_resets,
    _extract_info,
    _reply,
)

ApprovalResult: TypeAlias = (
    Artifact[Project]
    | Artifact[ChatReply]
    | Artifact[PendingQuestion]
    | tuple[Artifact[Project], Artifact[ChatReply]]
    | tuple[Artifact[Project], Artifact[ChatReply], Artifact[PendingQuestion]]
    | None
)


class _ApprovalStage(BaseNode):
    def __init__(self) -> None:
        super().__init__(
            produces=(Project, ChatReply, PendingQuestion),
            name="approval_stage",
        )

    async def run(
        self,
        user: Artifact[UserMsg] | None,
        project: Artifact[Project] | None,
        pending_questions: list[Artifact[PendingQuestion]],
        progress: Progress,
        llm: LLMProvider | None,
        effects: Effects,
    ) -> ApprovalResult:
        """HITL gate (§60): asks the approval question; the answer → assistant or a rebuild."""
        if user is None or project is None or project.data.stage != "final_approval":
            return None
        data = project.data
        pending = [
            p
            for p in pending_questions
            if p.data.kind == "approval" and not p.data.answered
        ]
        approval_text = _approval_text(data)
        question_artifact = Artifact(
            PendingQuestion(
                question=approval_text,
                kind=QuestionKind.APPROVAL,
            ),
            id=f"approval:{user.id}",
        )
        if not pending:
            # entering the stage: ask the question immediately, without waiting
            # for a new message
            if user.id != data.handled_msg:
                return (
                    Artifact(
                        data.model_copy(update={"handled_msg": user.id}),
                        id=project.id,
                    ),
                    Artifact(
                        _reply(
                            user.id,
                            approval_text,
                            kind=QuestionKind.APPROVAL,
                        ),
                        id=f"reply:{user.id}",
                    ),
                    question_artifact,
                )
            return question_artifact

        # the user answered the approval question
        if user.id == data.handled_msg:
            return None
        question_art = pending[0]
        answer = user.data.text.strip()
        progress("Думаю…")
        effects.update(
            question_art,
            answered=True,
            resolution=answer,
            resolved_at=datetime.now(UTC),
        )
        if _APPROVE_RE.match(answer):
            return (
                Artifact(
                    data.model_copy(
                        update={
                            "approved": True,
                            "stage": "assistant",
                            "handled_msg": user.id,
                        }
                    ),
                    id=project.id,
                ),
                Artifact(
                    _reply(
                        user.id,
                        "Отлично! План и смета утверждены. Теперь могу помогать "
                        "по ходу ремонта: этапы, материалы, цены.",
                    ),
                    id=f"reply:{user.id}",
                ),
            )

        # Anything that is not «да» is a request to change/clarify: extract the
        # edits and rebuild. On a budget/expense complaint, rebuild from the
        # "plan" stage (materials define the estimate), not just the estimate.
        new_info = await _extract_info(llm, progress, user.data.text, data.info)
        changed = changed_fields(data.info, new_info)
        target = rollback_target(changed)
        if not changed and _BUDGET_COMPLAINT.search(user.data.text):
            target = "plan"
        updates: dict[str, Any] = _downstream_resets(target)
        updates.update(
            {
                "info": ensure_geometry(new_info),
                "stage": target,
                "handled_msg": "",
            }
        )
        # no separate reply: the rebuild will pass and ApprovalStage will show
        # the updated proposal again (the same user.id gets overwritten by it).
        return Artifact(data.model_copy(update=updates), id=project.id)


approval_stage = _ApprovalStage()

__all__ = ["approval_stage"]
