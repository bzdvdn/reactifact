"""The outbox demo: one agent normally, two for the same-generation case."""

from reactifact import Agent, AgentBinding, Consume, Pipeline

from ..models import Order
from .order import process_order

order = AgentBinding(Agent("order", steps=[process_order]), consumes=[Consume(Order)])
mirror = AgentBinding(Agent("mirror", steps=[process_order]), consumes=[Consume(Order)])

AGENTS = [order]
DUPLICATE_AGENTS = [order, mirror]

#: The reusable definitions each scenario runs.
PIPELINE = Pipeline(agents=AGENTS, name="outbox")
DUPLICATE_PIPELINE = Pipeline(agents=DUPLICATE_AGENTS, name="outbox:duplicate")

__all__ = ["DUPLICATE_PIPELINE", "PIPELINE", "process_order"]
