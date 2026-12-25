"""Approval models: the typed answer, the classifier result and the decision."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from ...interrupt import QuestionKind

#: Existing apps use both spellings; new code should use "approval".
APPROVAL_KINDS = frozenset({QuestionKind.APPROVAL, QuestionKind.APPROVE})

ApprovalChoice = Literal["approve", "reject", "conditional", "ambiguous"]


class Approval(BaseModel):
    """Typed answer for a UI: two buttons instead of free text."""

    approved: bool


class ApprovalState(StrEnum):
    """Lifecycle outcome of applying a human approval to a bound decision."""

    APPROVED = "approved"
    REJECTED = "rejected"
    STALE = "stale"
    EXPIRED = "expired"
    #: Valid pre-0.46 approval verified with the frozen legacy canonicalizer.
    LEGACY = "legacy"
    #: Binding metadata/hash is absent or uses an unsupported verifier.
    UNVERIFIABLE = "unverifiable"


class ApprovalIntent(BaseModel):
    """The classifier's reading of a human answer."""

    decision: ApprovalChoice
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = ""
    conditions: list[str] = Field(default_factory=list)


class ApprovalDecision(BaseModel):
    """A durable, auditable interpretation of one `PendingQuestion`."""

    question_id: str
    decision: ApprovalChoice
    confidence: float
    reason: str = ""
    answer: str = ""
    conditions: list[str] = Field(default_factory=list)
    #: Hash of the policy/prompt that produced this decision (empty for typed
    #: answers and the deterministic parser).
    policy_hash: str = ""

    def allows(self, *, min_confidence: float = 0.8) -> bool:
        """Whether the action may proceed; ambiguity never does."""
        return self.decision == "approve" and self.confidence >= min_confidence


__all__ = [
    "APPROVAL_KINDS",
    "Approval",
    "ApprovalChoice",
    "ApprovalDecision",
    "ApprovalIntent",
    "ApprovalState",
]
