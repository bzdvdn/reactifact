"""Repair assistant agent — typed Flow stages (§71)."""

from reactifact import Flow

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

#: The reusable flow behind both transports.
FLOW = Flow(name="repair")
_user = FLOW.input(UserMsg)
_project = FLOW.input(Project)
_project_changed = _project.changed
_collect = FLOW.node(
    collect_stage,
    inputs={"user": _user, "project": _project_changed},
    name="collect_stage",
)
_pick = FLOW.node(
    pick_stage,
    inputs={"user": _user, "project": _project_changed},
    name="pick_stage",
)
_plan = FLOW.node(
    plan_stage,
    inputs={"project": _project_changed},
    name="plan_stage",
)
_estimate = FLOW.node(
    estimate_stage,
    inputs={"project": _project_changed},
    name="estimate_stage",
)
_approval = FLOW.node(
    approval_stage,
    inputs={"user": _user, "project": _project_changed},
    name="approval_stage",
    provenance=None,
)
_assistant = FLOW.node(
    assistant_stage,
    inputs={"user": _user, "project": _project_changed},
    name="assistant_stage",
)
FLOW.output(_assistant)

__all__ = [
    "FLOW",
    "approval_stage",
    "assistant_stage",
    "collect_stage",
    "estimate_stage",
    "pick_stage",
    "plan_stage",
]
