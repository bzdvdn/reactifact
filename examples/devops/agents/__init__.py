"""Devops demo agents: a chat router, three LLM specialists, render and memory.

Each public capability is one `Group`; the app-level `Pipeline` at the bottom
wires every agent to the artifacts that wake it and builds one reusable
`PIPELINE`. Reactions stay artifact-driven: a problem/report artifact is
created, and the bound steps run.
"""

from reactifact import Group, PendingAction, PendingQuestion, Pipeline
from reactifact.group import HITLToolGroup

from ..models import (
    AnsibleProblem,
    AnsibleReport,
    ChatReply,
    GitlabProblem,
    GitlabReport,
    K8sProblem,
    K8sReport,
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


#: k8s diagnostics: read-only tools + an approval-gated restart.
_K8sGroup = HITLToolGroup(
    name="k8s",
    system=K8S_SYSTEM,
    tools=[kubectl_get, kubectl_restart],
    steps=[build_k8s_report],
    max_steps=4,
    max_asks=1,
    resume_announce=_announce_answer,
)

#: GitLab problem triage: MR/commit search and CI pipeline status.
_GitlabGroup = HITLToolGroup(
    name="gitlab",
    system=GITLAB_SYSTEM,
    tools=[gitlab_search, gitlab_pipeline],
    steps=[build_gitlab_report],
    max_steps=4,
    max_asks=1,
    resume_announce=_announce_answer,
)

#: Ansible problem triage: playbook dry-run.
_AnsibleGroup = HITLToolGroup(
    name="ansible",
    system=ANSIBLE_SYSTEM,
    tools=[ansible_run],
    steps=[build_ansible_report],
    max_steps=4,
    max_asks=1,
    resume_announce=_announce_answer,
)

#: The devops definition: one Pipeline owns every reaction in the app.
PIPELINE = Pipeline(
    seed_type=UserMsg,
    answer_type=ChatReply,
    extra_terminal_types=[PendingAction, PendingQuestion],
    name="devops",
)
Route = PIPELINE.group(route_problem, on=UserMsg, name="route")
#: Each specialist is a fragment: a tool phase and a finish phase.
K8sGroups = PIPELINE.mount(_K8sGroup, on=K8sProblem)
GitlabGroups = PIPELINE.mount(_GitlabGroup, on=GitlabProblem)
AnsibleGroups = PIPELINE.mount(_AnsibleGroup, on=AnsibleProblem)
Render = PIPELINE.group(
    render_reply,
    on=[K8sReport, GitlabReport, AnsibleReport],
    name="render",
)
Memory = PIPELINE.group(
    remember_report,
    on=[K8sReport, GitlabReport, AnsibleReport],
    name="memory",
)

__all__ = [
    "AnsibleGroups",
    "GITLAB_SYSTEM",
    "GitlabGroups",
    "K8sGroups",
    "Memory",
    "PIPELINE",
    "Render",
    "Route",
]
