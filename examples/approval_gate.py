"""An approval gate in one chat: ask, interpret, and only then deploy.

Run it offline:

    python -m examples.approval_gate

The reusable part lives in `reactifact.recipes` (`InterpretApproval`,
`ClarifyApproval`, `ApprovalDecision`). `deploy_on_approval` below is
deliberately domain code: it decides what "approve" means for this app.
"""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Chat, Flow, PendingQuestion
from reactifact.interrupt import QuestionKind
from reactifact.recipes import (
    ApprovalDecision,
    add_approval_clarifier,
    add_approval_interpreter,
)


class Request(BaseModel):
    text: str
    session_id: str = ""


class Deployment(BaseModel):
    text: str


async def ask_approval(request: Artifact[Request]) -> Artifact[PendingQuestion]:
    """Ask a human to confirm the request with a free-text approval question."""
    return Artifact(
        PendingQuestion(
            question=f"Deploy {request.data.text!r} to production?",
            kind=QuestionKind.APPROVAL,
            notes={"request": request.data.text},
        ),
        id=f"ask:{request.id}",
    )


async def deploy_on_approval(
    decision: ApprovalDecision, request: Artifact[Request]
) -> Artifact[Deployment] | None:
    """Domain example: only an explicit `approve` runs the action."""
    if not decision.allows():
        return None
    return Artifact(
        Deployment(text=f"deployed {request.data.text!r}"),
        id=f"deployment:{request.id}",
    )


flow = Flow(
    name="approval-gate",
    allow_cycles=[PendingQuestion, ApprovalDecision],
)
_request = flow.input(Request)
_asked = flow.node(
    ask_approval,
    inputs={"request": _request},
    name="ask",
)
_decision = add_approval_interpreter(
    flow,
    source=_asked.changed,
    name="interpret",
)
add_approval_clarifier(flow, source=_decision, name="clarify")
_deploy = flow.node(
    deploy_on_approval,
    inputs={"decision": _decision, "request": _request.readonly()},
    name="decide",
)
flow.output(_deploy)

#: The runnable app; `Chat` is opened from it.
APP = flow.compile()

#: Compatibility alias.
FLOW = flow


def build_chat() -> Chat:
    return APP.chat(resume_pending=True)


async def main() -> dict[str, Any]:
    chat = build_chat()
    first = await chat.invoke("checkout", session_id="demo")
    second = await chat.invoke("yes, ship it", session_id="demo")
    return {"waiting": first, "answer": second}


if __name__ == "__main__":
    print(asyncio.run(main()))
