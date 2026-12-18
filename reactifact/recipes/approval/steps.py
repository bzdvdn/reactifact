"""Typed approval recipes: interpret an answered approval and clarify ambiguity."""

from __future__ import annotations

from typing import Any

from ...artifacts import Artifact
from ...context import Context
from ...flow import Flow, FlowStage, Human, Linked, NodeHandle, Port
from ...interrupt import PendingQuestion, QuestionKind
from ...provenance import DERIVED_FROM
from .classify import classify_approval
from .models import APPROVAL_KINDS, Approval, ApprovalDecision
from .policy import ApprovalPolicy


def _source_port(source: Port[Any] | NodeHandle[Any]) -> Port[Any]:
    return source.created if isinstance(source, NodeHandle) else source


def add_approval_interpreter(
    flow: Flow | FlowStage,
    *,
    source: Port[PendingQuestion] | NodeHandle[PendingQuestion],
    policy: ApprovalPolicy | None = None,
    name: str = "interpret",
) -> Port[ApprovalDecision]:
    """Mount a typed interpreter from an answered `PendingQuestion` to a decision."""
    source_port = _source_port(source)

    async def interpret(
        context: Context,
        question: Artifact[PendingQuestion],
    ) -> Linked[Artifact[ApprovalDecision]] | None:
        data = question.data
        if not data.answered or data.kind not in APPROVAL_KINDS:
            return None
        decision_id = f"approval:{question.id}"
        if context.get(decision_id) is not None:
            return None
        active_policy = policy or ApprovalPolicy()
        intent = await classify_approval(
            context.resources.llm, data, policy=active_policy
        )
        return Linked(
            Artifact(
                ApprovalDecision(
                    question_id=question.id,
                    answer=data.answer_text(),
                    policy_hash=active_policy.policy_hash,
                    **intent.model_dump(),
                ),
                id=decision_id,
            ),
            links=((DERIVED_FROM, question),),
        )

    node = flow.node(
        interpret,
        name=name,
        inputs={"question": source_port},
        provenance=None,
    )
    return node.case(ApprovalDecision)


def add_approval_clarifier(
    flow: Flow | FlowStage,
    *,
    source: Port[ApprovalDecision] | NodeHandle[ApprovalDecision],
    name: str = "clarify",
) -> Port[PendingQuestion]:
    """Mount the typed follow-up question for ambiguous/conditional decisions."""
    source_port = _source_port(source)

    async def clarify(
        context: Context,
        decision: Artifact[ApprovalDecision],
    ) -> Human[Approval] | None:
        data = decision.data
        if data.decision not in {"ambiguous", "conditional"}:
            return None
        if data.question_id.startswith("clarify:"):
            return None
        follow_id = f"clarify:{data.question_id}"
        if context.get(follow_id) is not None:
            return None
        return Human(
            "I couldn't read that as a clear approval. "
            "Please confirm explicitly: approve or reject?",
            kind=QuestionKind.APPROVAL,
            id=follow_id,
            notes={"approval_of": data.question_id},
        )

    node = flow.node(
        clarify,
        name=name,
        inputs={"decision": source_port},
        provenance=None,
    )
    return node.case(PendingQuestion)


__all__ = ["add_approval_clarifier", "add_approval_interpreter"]
