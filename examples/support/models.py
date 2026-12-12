"""Typed artifacts for the support/refund example.

Every artifact is a pydantic model; the pipeline routes on these types rather
than on a single mutable state dict. `query_id` ties the turn's artifacts back
to the `Question` that started it, so the chat adapter can project a reply.
"""

from __future__ import annotations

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


__all__ = ["Decision", "Order", "Policy", "Question", "Reply"]
