"""Northstar Support — a production-shaped refund agent.

A typed support pipeline over a local order book and refund policy:

    question -> order ─┐
                policy ├─> decision -> reply
                       └─> approval (when the amount is over the limit) -> reply

No graph to wire: the pipeline mounts steps on artifact types, and a `Join`
waits for the order and policy of the same order id. The refund arithmetic is
done in plain Python; an optional LLM only phrases the reply.

Run:  .venv/bin/python -m examples.support.main
Web:  .venv/bin/python -m examples.support.web
"""

from examples.support.pipeline import (
    PIPELINE,
    build_app,
    build_chat,
    build_resources,
)

__all__ = ["PIPELINE", "build_app", "build_chat", "build_resources"]
