"""The Flow node records an outbox intent; it never performs the I/O."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Artifact, Outbox

from ..models import Order, Receipt


class NotifyPayload(BaseModel):
    to: str
    order: str
    total: float


async def process_order(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[NotifyPayload]]:
    return (
        Artifact(
            Receipt(order_id=order.data.id, text=f"order {order.data.id} confirmed"),
            id=f"receipt:{order.data.id}",
        ),
        Outbox(
            NotifyPayload(
                to=order.data.customer,
                order=order.data.id,
                total=order.data.total,
            ),
            kind="notify",
            idempotency_key=f"notify:{order.data.id}",
        ),
    )


async def process_order_mirror(
    order: Artifact[Order],
) -> tuple[Artifact[Receipt], Outbox[NotifyPayload]]:
    return await process_order(order)
