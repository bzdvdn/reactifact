"""The step records the intent; it never performs the I/O."""

from __future__ import annotations

from reactifact import Artifact, Emit, step
from reactifact.interaction import Act

from ..models import Order, Receipt


@step
async def process_order(
    order: Artifact[Order],
) -> tuple[Emit[Receipt], Act]:
    return (
        Emit(
            Receipt(order_id=order.data.id, text=f"order {order.data.id} confirmed"),
            id=f"receipt:{order.data.id}",
        ),
        Act(
            "notify",
            key=f"notify:{order.data.id}",
            payload={
                "to": order.data.customer,
                "order": order.data.id,
                "total": order.data.total,
            },
        ),
    )
