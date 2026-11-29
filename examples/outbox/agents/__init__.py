"""The outbox demo: one agent normally, two for the same-generation case."""

from reactifact import Agent, Binding, Consume, Pipeline

from ..models import Order
from .order import process_order

order = Binding(Agent("order", steps=[process_order]), consumes=[Consume(Order)])
mirror = Binding(Agent("mirror", steps=[process_order]), consumes=[Consume(Order)])

AGENTS = [order]
DUPLICATE_AGENTS = [order, mirror]

#: The reusable definitions each scenario runs.
PIPELINE = Pipeline(name="outbox").add(AGENTS)
DUPLICATE_PIPELINE = Pipeline(name="outbox:duplicate").add(DUPLICATE_AGENTS)

__all__ = ["DUPLICATE_PIPELINE", "PIPELINE", "process_order"]
