"""devops router helpers — hint lexicons, decision schema, LLM route (§68→§67)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel
from reactifact import LLMProvider
from reactifact.structured import StructuredLLM

from ..prompts import ROUTE_SYSTEM

# keyword fallback for when the LLM is unavailable or undecided
_K8S_HINTS = (
    "k8s",
    "kubernetes",
    "кластер",
    "под",
    "поды",
    "pod",
    "pods",
    "деплоймент",
    "deployment",
    "crash",
    "replica",
    "cluster",
    "node",
    "container",
)
_GITLAB_HINTS = (
    "gitlab",
    "mr",
    "merge request",
    "ci",
    "pipeline",
    "пайплайн",
    "коммит",
    "commit",
)
_ANSIBLE_HINTS = ("ansible", "playbook", "плейбук", "inventory")

HELP_TEXT = (
    "I help with k8s, GitLab, and Ansible. For example:\n"
    "• «why is a pod in the cluster crashing?»\n"
    "• «what is the status of the GitLab pipeline?»\n"
    "• «what does the playbook say about the deploy?»"
)


_EXPLICIT_LATIN = {
    "k8s": re.compile(r"\b(?:k8s|kubernetes|kube)\b", re.IGNORECASE),
    "gitlab": re.compile(r"\bgitlab\b", re.IGNORECASE),
    "ansible": re.compile(r"\bansible\b", re.IGNORECASE),
}
_EXPLICIT_CYRILLIC = {
    "k8s": ("кубернетес", "кубер", "к8с"),
    "gitlab": ("гитлаб",),
    "ansible": ("ансибл",),
}


def explicit_target(text: str) -> str | None:
    """A system named explicitly in the question (only when unambiguous).

    Explicit named systems are an authoritative routing signal and must not be
    overridden by unrelated recalled report memory or a noisy LLM decision.
    If several systems are named, returns None and lets the LLM judge the
    subject of the question.
    """
    low = text.casefold()
    found: list[str] = []
    for target, pattern in _EXPLICIT_LATIN.items():
        if pattern.search(text):
            found.append(target)
    for target, hints in _EXPLICIT_CYRILLIC.items():
        if any(hint in low for hint in hints):
            found.append(target)
    unique = list(dict.fromkeys(found))
    return unique[0] if len(unique) == 1 else None


class RouteDecision(BaseModel):
    """Router decision: which system the question belongs to."""

    target: Literal["k8s", "gitlab", "ansible", "none"] = "none"


_route_prompt = StructuredLLM(RouteDecision, system=ROUTE_SYSTEM)


def keyword_target(text: str) -> str:
    low = text.lower()
    if any(hint in low for hint in _K8S_HINTS):
        return "k8s"
    if any(hint in low for hint in _GITLAB_HINTS):
        return "gitlab"
    if any(hint in low for hint in _ANSIBLE_HINTS):
        return "ansible"
    return "none"


async def route_target(llm: LLMProvider | None, text: str, *, memory: str = "") -> str:
    """LLM routing (reasoning, §68) with a deterministic keyword fallback (§67).

    `memory` is optional recalled context; it is shown to the LLM but never
    used by the deterministic fallback (keywords come from the question).
    """
    explicit = explicit_target(text)
    user = (
        f"Question:\n{text}"
        if not memory.strip()
        else (
            f"Question:\n{text}\n\n"
            "Known context (historical notes only — the question above decides "
            f"the system):\n{memory}"
        )
    )
    decision = await _route_prompt.call(llm, user=user)
    if explicit is not None:
        return explicit
    if decision is not None and decision.target in ("k8s", "gitlab", "ansible"):
        return decision.target
    return keyword_target(text)
