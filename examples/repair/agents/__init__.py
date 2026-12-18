"""Repair assistant agent — a NodeGroup of staged Flow nodes (§71)."""

from reactifact import Flow
from reactifact.flow.groups import NodeGroup

from ..models import ChatReply, Project, UserMsg
from ._stages import (
    approval_stage,
    assistant_stage,
    collect_stage,
    estimate_stage,
    pick_stage,
    plan_stage,
)

#: Single dispatcher: reacts to messages and project changes.
#:
#: `on=` is spelled out even though the runtime could derive triggers from the
#: nodes: the group owns the wake contract, and a reader should not have to
#: inspect six nodes to answer "when does the repair flow run?".
#:
#: Each stage is its own node with a deterministic guard; routing follows
#: `Project.stage` — the runtime builds links from the artifact state.
RepairFlow = NodeGroup(
    nodes=[
        collect_stage,
        pick_stage,
        plan_stage,
        estimate_stage,
        approval_stage,
        assistant_stage,
    ],
    on=[UserMsg, Project],
    name="repair_flow",
)


#: The reusable flow behind both transports.
FLOW = Flow(name="repair")
_user = FLOW.input(UserMsg)
_reply = FLOW.recipe(
    RepairFlow,
    source=_user,
    output=ChatReply,
    name="repair_flow",
)
FLOW.output(_reply)


__all__ = [
    "FLOW",
    "RepairFlow",
    "approval_stage",
    "assistant_stage",
    "collect_stage",
    "estimate_stage",
    "pick_stage",
    "plan_stage",
]
