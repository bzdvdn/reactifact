"""final_approval stage — the HITL gate (§60)."""

from __future__ import annotations

from typing import Any

from reactifact import (
    Artifact,
    Edit,
    Emit,
    LLMProvider,
    PendingQuestion,
    Progress,
    step,
)
from reactifact.interaction import Ask, Resume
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


@step(produces=(Project, ChatReply, PendingQuestion))
async def approval_stage(
    user: Artifact[UserMsg] | None,
    project: Artifact[Project] | None,
    pending_questions: list[Artifact[PendingQuestion]],
    progress: Progress,
    llm: LLMProvider | None,
) -> Any:
    """HITL gate (§60): asks the approval question; the answer → assistant or a rebuild."""
    if user is None or project is None or project.data.stage != "final_approval":
        return None
    data = project.data
    pending = [
        p
        for p in pending_questions
        if p.data.kind == "approval" and not p.data.answered
    ]
    if not pending:
        # entering the stage: ask the question immediately, without waiting
        # for a new message
        if user.id != data.handled_msg:
            return (
                Edit(project, handled_msg=user.id),
                Emit(
                    _reply(
                        user.id,
                        _approval_text(data),
                        kind=QuestionKind.APPROVAL,
                    ),
                    id=f"reply:{user.id}",
                ),
                Ask(_approval_text(data), kind=QuestionKind.APPROVAL),
            )
        return Ask(_approval_text(data), kind=QuestionKind.APPROVAL)

    # the user answered the approval question
    if user.id == data.handled_msg:
        return None
    question_art = pending[0]
    answer = user.data.text.strip()
    progress("Думаю…")
    resumed = Resume(question_art, answer)
    if _APPROVE_RE.match(answer):
        return (
            resumed,
            Edit(
                project,
                approved=True,
                stage="assistant",
                handled_msg=user.id,
            ),
            Emit(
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
    return resumed, Edit(project, **updates)


__all__ = ["approval_stage"]
