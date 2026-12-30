"""Devops demo agents: router branch, three specialists, render and memory.

The flow is explicit: typed input/output ports, union branch by result type,
an ``any_of`` fan-in for reports, and reusable agent recipes.
"""

from __future__ import annotations

from reactifact import Flow
from reactifact.provenance import DERIVED_FROM, SUPPORTED_BY
from reactifact.recipes import create_tool_agent
from reactifact.tools import DefaultToolPolicy

from ..models import (
    AnsibleProblem,
    AnsibleReport,
    ChatReply,
    GitlabProblem,
    GitlabReport,
    K8sProblem,
    K8sReport,
    RestartApproval,
    UserMsg,
)
from ..prompts import ANSIBLE_SYSTEM, GITLAB_SYSTEM, K8S_SYSTEM
from ..tools import (
    ansible_run,
    gitlab_pipeline,
    gitlab_search,
    kubectl_get,
    kubectl_restart,
)
from .memory import remember_report
from .reply import render_reply
from .reports import build_ansible_report, build_gitlab_report, build_k8s_report
from .router import route_problem


def _announce_answer(answer: str) -> str:
    return f"Accepted: «{answer}». Checking…"


def build_flow() -> Flow:
    """Build the devops flow: branch routing, specialists, render/memory."""
    flow = Flow(name="devops")
    msg = flow.input(UserMsg)
    route = flow.node(route_problem, inputs={"msg": msg}, name="route")
    k8s = route.case(K8sProblem)
    gitlab = route.case(GitlabProblem)
    ansible = route.case(AnsibleProblem)
    reply = route.case(ChatReply)

    k8s_report = create_tool_agent(
        flow,
        source=k8s,
        output=K8sReport,
        system=K8S_SYSTEM,
        tools=[kubectl_get, kubectl_restart],
        finish=build_k8s_report,
        hitl=True,
        tool_policy=DefaultToolPolicy(),
        name="k8s",
        max_steps=4,
        max_asks=1,
        approval_schema=RestartApproval,
        resume_announce=_announce_answer,
    )
    gitlab_report = create_tool_agent(
        flow,
        source=gitlab,
        output=GitlabReport,
        system=GITLAB_SYSTEM,
        tools=[gitlab_search, gitlab_pipeline],
        finish=build_gitlab_report,
        hitl=True,
        tool_policy=DefaultToolPolicy(),
        name="gitlab",
        max_steps=4,
        max_asks=1,
        resume_announce=_announce_answer,
    )
    ansible_report = create_tool_agent(
        flow,
        source=ansible,
        output=AnsibleReport,
        system=ANSIBLE_SYSTEM,
        tools=[ansible_run],
        finish=build_ansible_report,
        hitl=True,
        tool_policy=DefaultToolPolicy(),
        name="ansible",
        max_steps=4,
        max_asks=1,
        resume_announce=_announce_answer,
    )

    reports = flow.any_of(k8s_report, gitlab_report, ansible_report)

    render = flow.node(
        render_reply,
        inputs={"report": reports},
        name="render",
        provenance=SUPPORTED_BY,
    )
    flow.node(
        remember_report,
        inputs={"report": reports, "user": msg.readonly()},
        name="memory",
        provenance=DERIVED_FROM,
        priority=10,
    )

    flow.output(reply)
    flow.output(render)
    return flow


#: The devops definition: one typed flow owns every reaction in the app.
FLOW = build_flow()

__all__ = ["FLOW", "build_flow"]
