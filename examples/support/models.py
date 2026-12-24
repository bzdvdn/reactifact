"""Typed artifacts for the support/refund example.

Every artifact is a pydantic model; the pipeline routes on these types rather
than on a single mutable state dict. `query_id` ties the turn's artifacts back
to the `Question` that started it, so the chat adapter can project a reply.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class Question(BaseModel):
    text: str
    order_id: str = ""


class Order(BaseModel):
    order_id: str
    query_id: str = ""
    customer: str
    item: str
    total: float
    currency: str = "USD"
    status: str = "delivered"
    days_since_delivery: int = 0


class Policy(BaseModel):
    order_id: str
    query_id: str = ""
    text: str = ""
    citations: list[str] = Field(default_factory=list)
    window_days: int = 30
    auto_refund_limit: float = 100.0
    currency: str = "USD"
    policy_version: str = ""
    approval_ttl_seconds: int = 3600


class Decision(BaseModel):
    order_id: str
    query_id: str = ""
    approved: bool
    needs_approval: bool
    amount: float
    currency: str = "USD"
    reason: str
    window_days: int
    auto_refund_limit: float
    policy_version: str = ""
    #: External side-effect idempotency key for this refund decision:
    #: the business order key (`refund:<order_id>`), never derived from a
    #: per-question artifact id or policy version (policy_version stays in the
    #: Decision content hash/audit).
    refund_key: str = ""


class ApprovalState(StrEnum):
    """Outcome of applying a human approval to a refund decision."""

    APPROVED = "approved"
    REJECTED = "rejected"
    STALE = "stale"
    EXPIRED = "expired"
    #: Valid pre-0.46 approval verified with the legacy canonicalizer.
    LEGACY = "legacy"


class Reply(BaseModel):
    order_id: str
    query_id: str = ""
    text: str
    amount: float = 0.0
    currency: str = "USD"
    approved: bool = False
    needs_approval: bool = False
    citations: list[str] = Field(default_factory=list)
    escalated: bool = False
    #: Set on HITL replies so an expired/stale approval is not read as a
    #: human rejection in the audit trail.
    approval_state: ApprovalState | None = None


__all__ = ["ApprovalState", "Decision", "Order", "Policy", "Question", "Reply"]
