"""Repair assistant agent — a container over the staged Steps (§71)."""

from reactifact import Agent, Binding, Consume, PendingQuestion, Pipeline

from ..models import ChatReply, Project, UserMsg
from ..services import Catalog, ImageRenderSettings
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
#: `consumes` is spelled out even though the runtime could derive triggers from
#: the steps: the agent owns the wake contract, and a reader should not have to
#: inspect six steps to answer "when does the repair flow run?".
#:
#: Each stage is its own Step with a deterministic guard; routing follows
#: `Project.stage` — the runtime builds links from the artifact state.
RepairFlow = Binding(
    Agent(
        "repair_flow",
        steps=[
            collect_stage,
            pick_stage,
            plan_stage,
            estimate_stage,
            approval_stage,
            assistant_stage,
        ],
    ),
    consumes=[Consume(UserMsg), Consume(Project)],
)


#: The reusable definition behind both transports.
PIPELINE = Pipeline(
    name="repair",
    seed_type=UserMsg,
    answer_type=ChatReply,
    extra_seed_types=[Catalog, ImageRenderSettings],
    extra_terminal_types=[PendingQuestion],
).add([RepairFlow])


__all__ = [
    "PIPELINE",
    "RepairFlow",
    "approval_stage",
    "assistant_stage",
    "collect_stage",
    "estimate_stage",
    "pick_stage",
    "plan_stage",
]
