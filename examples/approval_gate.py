"""An approval gate in one chat: ask, interpret, and only then deploy.

Run it offline:

    python -m examples.approval_gate

The reusable part lives in `reactifact.recipes` (`InterpretApproval`,
`ClarifyApproval`, `ApprovalDecision`). `DeployOnApproval` below is deliberately
domain code: it decides what "approve" means for this app.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from pydantic import BaseModel
from reactifact import (
    Application,
    Binding,
    Chat,
    Consume,
    PendingQuestion,
    Pipeline,
    Select,
    Step,
)
from reactifact.interaction import Ask
from reactifact.interrupt import QuestionKind
from reactifact.recipes import ApprovalDecision, ApprovalFlow


class Request(BaseModel):
    text: str
    session_id: str = ""


class Deployment(BaseModel):
    text: str


class AskApproval(Step):
    """Ask a human to confirm the request."""

    async def run(self, request: Request) -> Ask:
        return Ask(
            f"Deploy {request.text!r} to production?",
            kind=QuestionKind.APPROVAL,
            notes={"request": request.text},
        )


class DeployOnApproval(Step):
    """Domain example: only an explicit `approve` runs the action."""

    # Wait for the decision; Request is only a read-only input.
    produces = (Deployment,)

    async def run(
        self,
        decision: Annotated[ApprovalDecision, Select.on_create()],
        request: Annotated[Request, Select.data_only()],
    ) -> Deployment | None:
        if not decision.allows():
            return None
        return Deployment(text=f"deployed {request.text!r}")


#: Ask for approval, then let `ApprovalFlow` interpret the answer.
APPROVAL = Binding(
    steps=[
        AskApproval(),  # create the PendingQuestion
        *ApprovalFlow(
            steps=[DeployOnApproval()],  # domain action
        ),
    ],
    consumes=[Consume(Request), Consume(PendingQuestion), Consume(ApprovalDecision)],
    name="approval",
)


PIPELINE = Pipeline(
    seed_type=Request,
    answer_type=Deployment,
    allow_cycles=[PendingQuestion, ApprovalDecision],
)
PIPELINE.mount(APPROVAL)

#: The runnable app; `Chat` is opened from it.
APP = Application(PIPELINE)


def build_chat() -> Chat:
    return APP.chat(resume_pending=True)


async def main() -> dict[str, Any]:
    chat = build_chat()
    first = await chat.invoke("checkout", session_id="demo")
    second = await chat.invoke("yes, ship it", session_id="demo")
    return {"waiting": first, "answer": second}


if __name__ == "__main__":
    print(asyncio.run(main()))
