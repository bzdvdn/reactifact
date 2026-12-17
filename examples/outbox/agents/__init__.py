"""The outbox demo: one node normally, two producers for same-generation dedupe."""

from reactifact import Flow

from ..models import Order, Receipt
from .order import process_order, process_order_mirror

FLOW = Flow(name="outbox")
_order = FLOW.input(Order)
FLOW.output(FLOW.node(process_order, inputs={"order": _order}, name="process_order"))

DUPLICATE_FLOW = Flow(name="outbox:duplicate")
_duplicate_order = DUPLICATE_FLOW.input(Order)
DUPLICATE_FLOW.output(
    DUPLICATE_FLOW.node(
        process_order,
        inputs={"order": _duplicate_order},
        name="process_order",
    )
)
DUPLICATE_FLOW.output(
    DUPLICATE_FLOW.node(
        process_order_mirror,
        inputs={"order": _duplicate_order},
        name="process_order_mirror",
    )
)

__all__ = [
    "DUPLICATE_FLOW",
    "FLOW",
    "NotifyPayload",
    "process_order",
    "process_order_mirror",
]
