"""The outbox demo: one agent normally, two for the same-generation case."""

from reactifact import Binding, Consume, Pipeline

from ..models import Order, Receipt
from .order import process_order

order = Binding(steps=[process_order], consumes=[Consume(Order)], name="order")
mirror = Binding(steps=[process_order], consumes=[Consume(Order)], name="mirror")

AGENTS = [order]
DUPLICATE_AGENTS = [order, mirror]

#: The reusable definitions each scenario runs.
PIPELINE = Pipeline(
    name="outbox",
    seed_type=Order,
    answer_type=Receipt,
    extra_terminal_types=["PendingAction"],
)
PIPELINE.mount(AGENTS)
DUPLICATE_PIPELINE = Pipeline(
    name="outbox:duplicate",
    seed_type=Order,
    answer_type=Receipt,
    extra_terminal_types=["PendingAction"],
)
DUPLICATE_PIPELINE.mount(DUPLICATE_AGENTS)

__all__ = ["DUPLICATE_PIPELINE", "PIPELINE", "process_order"]
