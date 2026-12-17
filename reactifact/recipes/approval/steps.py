"""Approval steps: interpret an answer, clarify ambiguity, and the ready list."""

from __future__ import annotations

from collections.abc import Sequence

from ..._step.select import Select
from ...artifacts import Artifact
from ...context import Context
from ...flow import Flow, Port
from ...flow.nodes import BaseNode
from ...flow.primitives import Human, Linked
from ...interrupt import PendingQuestion, QuestionKind
from ...provenance import DERIVED_FROM
from ...providers import LLMProvider
from .classify import classify_approval
from .models import APPROVAL_KINDS, Approval, ApprovalDecision
from .policy import ApprovalPolicy


class InterpretApproval(BaseNode):
    """Turn one answered approval question into an `ApprovalDecision`."""

    produces = (ApprovalDecision,)

    def __init__(self, policy: ApprovalPolicy | None = None):
        super().__init__(
            artifact_type=ApprovalDecision,
            selects={
                "question": Select.idempotent(
                    PendingQuestion,
                    id_of=lambda question: f"approval:{question.id}",
                    condition=lambda question: (
                        question.data.answered and question.data.kind in APPROVAL_KINDS
                    ),
                ),
            },
        )
        self.policy = policy or ApprovalPolicy()

    async def run(
        self,
        question: Artifact[PendingQuestion],
        llm: LLMProvider | None,
    ) -> Linked[Artifact[ApprovalDecision]] | None:
        data = question.data
        if data.kind not in APPROVAL_KINDS:
            return None
        decision_id = f"approval:{question.id}"
        intent = await classify_approval(llm, data, policy=self.policy)
        return Linked(
            Artifact(
                ApprovalDecision(
                    question_id=question.id,
                    answer=data.answer_text(),
                    policy_hash=self.policy.policy_hash,
                    **intent.model_dump(),
                ),
                id=decision_id,
            ),
            links=((DERIVED_FROM, question),),
        )


class ClarifyApproval(BaseNode):
    """Ask a typed follow-up when an answer is ambiguous or conditional.

    The follow-up uses `Approval` (`{"approved": bool}`), so a UI can render two
    buttons. One round only; a still-ambiguous answer stays ambiguous.
    """

    produces = (PendingQuestion,)
    question_text = (
        "I couldn't read that as a clear approval. "
        "Please confirm explicitly: approve or reject?"
    )

    async def run(
        self,
        context: Context,
        decision: ApprovalDecision,
    ) -> Human[Approval] | None:
        if decision.decision not in {"ambiguous", "conditional"}:
            return None
        if decision.question_id.startswith("clarify:"):
            return None  # one clarification round, no loop
        follow_id = f"clarify:{decision.question_id}"
        # One clarification round only: a clarify-of-clarify must not loop, so
        # the guard is semantic, not just an idempotency check.
        if context.get(follow_id) is not None:
            return None
        return Human[Approval](
            self.question_text,
            kind=QuestionKind.APPROVAL,
            id=follow_id,
            notes={"approval_of": decision.question_id},
        )


class ApprovalFlow(list[BaseNode]):
    """The approval machinery as a ready step list.

    `ApprovalFlow` hides `InterpretApproval` and `ClarifyApproval`:

        flow = ApprovalFlow(
            policy=policy,
            steps=[DeployOnApproval()],   # your domain action
        )
        pipeline = Pipeline()
        pipeline.mount([AskApproval(), *flow])

    The result is a plain step list, not an `NodeGroup`: the runtime still
    derives scheduling from each step's `reads`. Pass `clarify=False` when
    the app handles ambiguous answers itself.
    """

    def __init__(
        self,
        *,
        policy: ApprovalPolicy | None = None,
        steps: Sequence[BaseNode] = (),
        clarify: bool = True,
    ):
        built: list[BaseNode] = [InterpretApproval(policy=policy)]
        if clarify:
            built.append(ClarifyApproval())
        built.extend(steps)
        super().__init__(built)


def add_approval_interpreter(
    flow: Flow,
    *,
    source: Port[PendingQuestion],
    policy: ApprovalPolicy | None = None,
    name: str = "interpret",
) -> Port[ApprovalDecision]:
    """Mount `InterpretApproval` on a typed `PendingQuestion` port."""
    return flow._include_recipe(
        InterpretApproval(policy=policy),
        source=source,
        output_type=ApprovalDecision,
        name=name,
    )


def add_approval_clarifier(
    flow: Flow,
    *,
    source: Port[ApprovalDecision],
    name: str = "clarify",
) -> Port[PendingQuestion]:
    """Mount `ClarifyApproval` on a typed `ApprovalDecision` port."""
    return flow._include_recipe(
        ClarifyApproval(),
        source=source,
        output_type=PendingQuestion,
        name=name,
    )


__all__ = [
    "ApprovalFlow",
    "ClarifyApproval",
    "InterpretApproval",
    "add_approval_clarifier",
    "add_approval_interpreter",
]
