"""devops router — a question becomes the right LLM agent's problem artifact.

The router returns the concrete typed problem (or a direct reply) union; the
flow branches on the returned model type, so no technical decision artifact
or converter nodes are needed.
"""

from __future__ import annotations

import logging

from reactifact import Artifact, Flow, LLMProvider, Progress
from reactifact.authz import Access
from reactifact.recipes import MemoryStore

from ..models import (
    AnsibleProblem,
    ChatReply,
    GitlabProblem,
    K8sProblem,
    UserMsg,
)
from .common import HELP_TEXT, explicit_target, route_target

logger = logging.getLogger(__name__)


async def route_problem(
    msg: Artifact[UserMsg],
    access: Access,
    memory: MemoryStore | None,
    llm: LLMProvider | None,
    progress: Progress,
) -> K8sProblem | GitlabProblem | AnsibleProblem | ChatReply:
    """Base chat: question → the matching specialist's problem artifact."""
    progress("Parsing the question…")

    explicit = explicit_target(msg.data.text)
    memory_text = ""
    if memory is not None:
        try:
            hits = await memory.recall(msg.data.text, k=3, tags={"kind": "report"})
        except Exception:
            # Recall is an enhancement: a broken/unavailable memory backend
            # must not take the whole routing turn down with it.
            logger.warning("devops memory recall failed; routing without it")
        else:
            relevant = [
                hit
                for hit in hits
                if hit.score > 0
                and (explicit is None or hit.record.tags.get("system", "") == explicit)
            ]
            memory_text = "\n".join(
                f"[{hit.record.tags.get('system', 'report')}] {hit.record.text}"
                for hit in relevant
            )

    target = await route_target(llm, msg.data.text, memory=memory_text)
    if target != "none" and not access.can("run", target):
        return ChatReply(
            query_id=msg.id,
            text=(
                f"Access denied: this user may not run the {target!r} "
                "agent. Ask an admin for the required capability."
            ),
            kind="denied",
        )
    if target == "k8s":
        return K8sProblem(text=msg.data.text, query_id=msg.id)
    if target == "gitlab":
        return GitlabProblem(text=msg.data.text, query_id=msg.id)
    if target == "ansible":
        return AnsibleProblem(text=msg.data.text, query_id=msg.id)
    return ChatReply(query_id=msg.id, text=HELP_TEXT)


def build_route_flow(*, name: str) -> Flow:
    """The reusable routing half: UserMsg -> typed problem/reply outputs."""
    flow = Flow(name=name)
    msg = flow.input(UserMsg)
    route = flow.node(route_problem, inputs={"msg": msg}, name="route")
    flow.output(route.case(K8sProblem))
    flow.output(route.case(GitlabProblem))
    flow.output(route.case(AnsibleProblem))
    flow.output(route.case(ChatReply))
    return flow


__all__ = ["build_route_flow", "route_problem"]
