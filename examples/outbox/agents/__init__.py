"""The outbox demo: one node normally, two producers for same-generation dedupe."""

from reactifact.flow.legacy import Flow

from ..models import Order, Receipt
from .order import process_order, process_order_mirror

FLOW = Flow(name="outbox")
FLOW.node(process_order)
FLOW.start(process_order).finish(process_order, answer=Receipt)

DUPLICATE_FLOW = Flow(name="outbox:duplicate")
DUPLICATE_FLOW.node_group([process_order, process_order_mirror], name="orders")
DUPLICATE_FLOW.start(process_order).finish(process_order, answer=Receipt)

__all__ = [
    "DUPLICATE_FLOW",
    "FLOW",
    "NotifyPayload",
    "process_order",
    "process_order_mirror",
]
