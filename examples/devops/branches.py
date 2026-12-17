"""Devops, git-style: parallel investigations on branches, then a merge.

Run: ``python -m examples.devops.branches`` (no API key, no tools).

Two scenarios:

1. clean: one branch per problem type; the branches produce *different* report
   artifacts, so the three-way merge is conflict-free; a compose step then
   consumes all reports and produces the reply;
2. conflict: both branches update the same artifact id differently; `merge`
   raises `MergeConflict` and applies nothing, then an explicit policy resolves
   it — the same shape as resolving a git conflict by hand.

Traces: every runtime writes to the same `TraceStore`; branch runs carry
``metadata={"branch": ..., "parent_run_id": ...}``, so the dashboard can group
them under the planning run instead of showing unrelated turns.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel
from reactifact import (
    SUPPORTED_BY,
    Application,
    Artifact,
    Budget,
    Context,
    Linked,
    MergeConflict,
    RunConfig,
    RuntimeResources,
)
from reactifact._step import Select
from reactifact.flow._reactive import Flow
from reactifact.flow.groups import NodeGroup
from reactifact.flow.nodes import BaseNode
from reactifact.tracing import Tracer, TraceStore

from .models import (
    AnsibleProblem,
    AnsibleReport,
    ChatReply,
    GitlabProblem,
    GitlabReport,
    K8sProblem,
    K8sReport,
    UserMsg,
)


class Note(BaseModel):
    text: str


class MergeSignal(BaseModel):
    """The fan-in barrier: compose runs after this signal, not on a report."""


async def plan(
    msg: UserMsg,
) -> tuple[
    Artifact[K8sProblem],
    Artifact[GitlabProblem],
    Artifact[AnsibleProblem],
]:
    """One question → three independent problem artifacts."""
    qid = f"q:{msg.text[:12]}"
    return (
        Artifact(K8sProblem(text=msg.text, query_id=qid), id=f"k8s:{qid}"),
        Artifact(GitlabProblem(text=msg.text, query_id=qid), id=f"gitlab:{qid}"),
        Artifact(AnsibleProblem(text=msg.text, query_id=qid), id=f"ansible:{qid}"),
    )


async def investigate_k8s(problem: K8sProblem) -> K8sReport:
    return K8sReport(
        query_id=problem.query_id,
        text="k8s: worker-2f1 is OOMKilled; rollout is backing off",
    )


async def investigate_gitlab(problem: GitlabProblem) -> GitlabReport:
    return GitlabReport(
        query_id=problem.query_id,
        text="gitlab: pipeline #4821 failed on deploy; MR !1842 merged",
    )


async def investigate_ansible(problem: AnsibleProblem) -> AnsibleReport:
    return AnsibleReport(
        query_id=problem.query_id,
        text="ansible: playbook dry-run failed on one host (role: web)",
    )


async def compose(
    _signal: MergeSignal,
    k8s: Annotated[Artifact[K8sReport], Select[K8sReport].read_only()],
    gitlab: Annotated[Artifact[GitlabReport], Select[GitlabReport].read_only()],
    ansible: Annotated[Artifact[AnsibleReport], Select[AnsibleReport].read_only()],
) -> Linked[ChatReply]:
    """After merge: all three reports are in one context, compose the reply."""
    return Linked(
        ChatReply(
            query_id=k8s.data.query_id,
            text="\n".join([k8s.data.text, gitlab.data.text, ansible.data.text]),
        ),
        links=(
            (SUPPORTED_BY, k8s),
            (SUPPORTED_BY, gitlab),
            (SUPPORTED_BY, ansible),
        ),
    )


async def signal_merge(
    k8s: K8sReport,
    gitlab: GitlabReport,
    ansible: AnsibleReport,
) -> MergeSignal:
    """Reactive fan-in: all reports exist → emit the merge barrier."""
    return MergeSignal()


_PLAN = BaseNode.from_callable(plan, provenance=None)
_INVESTIGATE_K8S = BaseNode.from_callable(investigate_k8s)
_INVESTIGATE_GITLAB = BaseNode.from_callable(investigate_gitlab)
_INVESTIGATE_ANSIBLE = BaseNode.from_callable(investigate_ansible)
_SIGNAL_MERGE = BaseNode.from_callable(signal_merge)
_COMPOSE = BaseNode.from_callable(compose, provenance=None)

Compose = NodeGroup(
    nodes=[_COMPOSE],
    on=MergeSignal,
    name="compose",
)


def _unit_steps(unit: BaseNode | NodeGroup) -> list[BaseNode]:
    if isinstance(unit, NodeGroup):
        return [step for step in unit.steps or () if isinstance(step, BaseNode)]
    return [unit]


def _app(
    steps: list[BaseNode | NodeGroup],
    *,
    seeds: list[type[Any]] | None = None,
) -> Application:
    produced = list(
        dict.fromkeys(
            produced
            for unit in steps
            for step in _unit_steps(unit)
            for produced in step.produces or ()
        )
    )
    flow = Flow(
        name="branch",
        extra_seed_types=seeds or (),
        # A dynamic slice: every artifact its nodes produce is an output.
        extra_terminal_types=produced,
    )
    handles: list[BaseNode] = []
    for unit in steps:
        if isinstance(unit, NodeGroup):
            flow.include(unit)
            handles.extend(_unit_steps(unit))
        else:
            flow.include(unit, name=unit.name)
            handles.append(unit)
    if handles:
        flow.start(handles[0])
        last = handles[-1]
        if last.produces:
            flow.finish(last, answer=last.produces[0])
        else:
            flow.finish(last)
    return flow.compile(
        config=RunConfig(budget=Budget(max_runs=10)),
        validate=False,
    )


def _run(
    context: Context,
    steps: list[BaseNode | NodeGroup],
    tracer: Tracer,
    *,
    branch: str,
    parent: str = "",
) -> str:
    seeds = list(dict.fromkeys(type(a.data) for a in context.list_artifacts()))
    runtime = _app(steps, seeds=seeds or [UserMsg]).runtime(
        context, tracer=tracer, trace_scope="devops"
    )
    runtime.run(request={"trace_metadata": {"branch": branch, "parent_run_id": parent}})
    return runtime.run_id


def reactive_scenario(tracer: Tracer) -> Context:
    """Same work, no branches: one run, steps fan out in one generation."""
    base = Context(resources=RuntimeResources())
    base.create(UserMsg(text="checkout is down: k8s, gitlab and ansible please"))
    runtime = _app(
        [
            _PLAN,
            _INVESTIGATE_K8S,
            _INVESTIGATE_GITLAB,
            _INVESTIGATE_ANSIBLE,
            _SIGNAL_MERGE,
            Compose,
        ],
        seeds=[UserMsg],
    ).runtime(base, tracer=tracer, trace_scope="devops")
    runtime.run(request={"trace_metadata": {"branch": "reactive"}})
    return base


def clean_scenario(tracer: Tracer) -> tuple[Context, str]:
    """Plan on the base, investigate on three forks, merge, compose."""
    base = Context(resources=RuntimeResources())
    base.create(UserMsg(text="checkout is down: k8s, gitlab and ansible please"))

    base_run = _run(base, [_PLAN], tracer, branch="plan")

    forks: list[tuple[str, Context]] = []
    problem_types = {
        "k8s": K8sProblem,
        "gitlab": GitlabProblem,
        "ansible": AnsibleProblem,
    }
    for name, investigate in (
        ("k8s", _INVESTIGATE_K8S),
        ("gitlab", _INVESTIGATE_GITLAB),
        ("ansible", _INVESTIGATE_ANSIBLE),
    ):
        fork = base.branch(name=name)
        problem = fork.latest(problem_types[name])
        assert problem is not None
        fork.touch(problem.id)  # branch-local event
        _run(fork, [investigate], tracer, branch=name, parent=base_run)
        forks.append((name, fork))

    for name, fork in forks:
        base.merge(fork, message=f"merge {name}")
    base.create(MergeSignal())
    _run(base, [Compose], tracer, branch="compose", parent=base_run)
    return base, base_run


def conflict_scenario(tracer: Tracer) -> Context:
    """Both forks edit the same id → MergeConflict, then an explicit policy."""
    base = Context(resources=RuntimeResources())
    base.create(Note(text="base"), id="note:1")

    left = base.branch(name="left")
    right = base.branch(name="right")
    left.update("note:1", Note(text="left edit"))
    right.update("note:1", Note(text="right edit"))

    base.merge(left)
    try:
        base.merge(right)
    except MergeConflict as conflict:
        message = conflict.conflicts[0]
        print(f"  conflict: {message}")
    else:  # pragma: no cover - the demo is supposed to conflict
        raise AssertionError("expected MergeConflict")

    base.merge(
        right,
        policies={Note: lambda mine, theirs: Note(text=f"{mine.text} + {theirs.text}")},
    )
    note = base.latest(Note)
    assert note is not None
    print(f"  resolved: {note.data.text!r}")
    return base


async def _print_traces(store: TraceStore, title: str) -> None:
    roots = (
        await store.query(parent_run_id="", sort="started_at", order="asc", limit=50)
    )["items"]
    print(f"\n{title} traces (tree):")

    async def emit(item: Any, depth: int = 0) -> None:
        trace = await store.get(item["id"])
        if trace is None:
            return
        indent = "  " * depth
        print(
            f"{indent}{trace.id[:8]} branch={trace.branch or '?':<8} "
            f"outcome={trace.outcome}"
        )
        for span in trace.spans:
            steps = ", ".join(run.name for run in span.produces)
            print(
                f"{indent}  {span.agent:<10} on "
                f"{span.event_artifact_type or '-':<14} → {steps or '-'}"
            )
        for child in await store.children(trace.id, limit=50):
            await emit(child, depth + 1)

    for root in roots:
        await emit(root)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        reactive_store = TraceStore(str(Path(tmp) / "reactive.db"))
        print("reactive fan-in (no branches):")
        context = reactive_scenario(Tracer(store=reactive_store))
        reply = context.latest(ChatReply)
        assert reply is not None
        print(f"  answer: {reply.data.text.splitlines()[0]} …")
        print("  provenance:")
        for link in context.why(reply):
            print("    " * link.depth, link.relation, type(link.artifact.data).__name__)
        asyncio.run(_print_traces(reactive_store, "reactive"))

        store = TraceStore(str(Path(tmp) / "traces.db"))
        tracer = Tracer(store=store)

        print("\nclean merge:")
        context, _ = clean_scenario(tracer)
        reply = context.latest(ChatReply)
        assert reply is not None
        print("  answer:")
        for line in reply.data.text.splitlines():
            print(f"    {line}")
        print(
            "  reports:",
            ", ".join(
                artifact.id
                for report in (K8sReport, GitlabReport, AnsibleReport)
                for artifact in context.list_artifacts(report)
            ),
        )
        print("  provenance:")
        for link in context.why(reply):
            print("    " * link.depth, link.relation, type(link.artifact.data).__name__)

        print("\nconflicting merge:")
        conflict_scenario(tracer)

        asyncio.run(_print_traces(store, "branch/merge"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
