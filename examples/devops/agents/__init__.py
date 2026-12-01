"""Devops demo agents: a chat router, three LLM specialists, render and memory.

Each public capability is one `Agent`; the app-level `Pipeline` at the bottom
wires every agent to the artifacts that wake it and builds one reusable
`PIPELINE`. Reactions stay artifact-driven: a problem/report artifact is
created, and the bound steps run.
"""

from reactifact import Agent, Consume, PendingAction, PendingQuestion, Pipeline
from reactifact.agent import HITLToolAgent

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
_K8sAgent = HITLToolAgent(
    name="k8s",
    system=K8S_SYSTEM,
    tools=[kubectl_get, kubectl_restart],
    steps=[build_k8s_report],
    max_steps=4,
    max_asks=1,
    resume_announce=_announce_answer,
)

#: GitLab problem triage: MR/commit search and CI pipeline status.
_GitlabAgent = HITLToolAgent(
    name="gitlab",
    system=GITLAB_SYSTEM,
    tools=[gitlab_search, gitlab_pipeline],
    steps=[build_gitlab_report],
    max_steps=4,
    max_asks=1,
    resume_announce=_announce_answer,
)

#: Ansible problem triage: playbook dry-run.
_AnsibleAgent = HITLToolAgent(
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
Route = PIPELINE.agent(route_problem, consumes=[Consume(UserMsg)], name="route")
#: Each specialist is a fragment: a tool phase and a finish phase.
K8sAgents = PIPELINE.mount(_K8sAgent, consumes=[Consume(K8sProblem)])
GitlabAgents = PIPELINE.mount(_GitlabAgent, consumes=[Consume(GitlabProblem)])
AnsibleAgents = PIPELINE.mount(_AnsibleAgent, consumes=[Consume(AnsibleProblem)])
Render = PIPELINE.agent(
    render_reply,
    consumes=[Consume(K8sReport), Consume(GitlabReport), Consume(AnsibleReport)],
    name="render",
)
Memory = PIPELINE.agent(
    remember_report,
    consumes=[Consume(K8sReport), Consume(GitlabReport), Consume(AnsibleReport)],
    name="memory",
)

__all__ = [
    "AnsibleAgents",
    "GITLAB_SYSTEM",
    "GitlabAgents",
    "K8sAgents",
    "Memory",
    "PIPELINE",
    "Render",
    "Route",
]
