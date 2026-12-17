"""The clean node-first ``Flow`` authoring core.

``Flow`` is the new single authoring object: typed callables registered as
nodes, explicit ``node_group`` only when scheduling/commit/policy is shared,
start/finish inferred contracts, and typed result primitives.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    DERIVED_FROM,
    SUPPORTED_BY,
    Artifact,
    Chat,
    Context,
    Daemon,
    Deleted,
    Deletion,
    FakeLLM,
    Human,
    Linked,
    Outbox,
    PendingAction,
    PendingQuestion,
    Progress,
    RetryPolicy,
    RunConfig,
    RuntimeResources,
    tool,
)
from reactifact._group.tool import ToolUseGroup
from reactifact._pipeline import StagedSchedule
from reactifact._step import Select
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.flow._reactive import Flow
from reactifact.flow.groups import NodeGroup
from reactifact.flow.nodes import BaseNode
from reactifact.recipes.plan_execute import PlanExecute
from reactifact.session import SessionStore
from reactifact.tools.use import ToolAnswer, ToolUse
from reactifact.tracing import Tracer, TraceStore


class Ticket(BaseModel):
    text: str
    email: str = "ada@example.com"


class Check(BaseModel):
    topic: str
    covered: bool


class Decision(BaseModel):
    verdict: str


class Reply(BaseModel):
    text: str


class Approval(BaseModel):
    approved: bool
    note: str = ""


class Email(BaseModel):
    to: str
    subject: str
    body: str


class Target(BaseModel):
    text: str


def _support_flow() -> Flow:
    flow = Flow(name="support")

    @flow.node
    def check(ticket: Ticket) -> Check:
        return Check(
            topic="refund" if "refund" in ticket.text else "other",
            covered="refund" in ticket.text,
        )

    @flow.node(
        selects={"check": Select[Check].by_field("topic", "refund")},
        provenance=SUPPORTED_BY,
    )
    def decide(check: Check) -> Decision:
        return Decision(verdict="approve" if check.covered else "escalate")

    @flow.node
    def reply(decision: Decision, ticket: Ticket) -> Reply:
        return Reply(text=f"{decision.verdict}: {ticket.text}")

    flow.start(check).finish(reply)
    return flow


def test_flow_nodes_infer_start_finish_and_compile() -> None:
    flow = _support_flow()
    assert flow.seed_type is Ticket
    assert flow.answer_type is Reply
    assert [g.name for g in flow.pipeline.groups] == ["check", "decide", "reply"]
    assert "Reply" in flow.mermaid()

    app = flow.compile(resources=RuntimeResources())
    result = app.run(Ticket(text="I need a refund"))

    reply = result.latest(Reply)
    assert reply is not None
    assert reply.data.text == "approve: I need a refund"
    # node provenance default on ``reply`` links both typed inputs.
    related = {
        a.data_type.rsplit(".", 1)[-1]
        for a in result.context.related(reply.id, DERIVED_FROM)
    }
    assert {"Decision", "Ticket"} <= related

    with pytest.raises(TypeError, match="expects a Ticket seed"):
        app.run(Decision(verdict="wrong seed"))


def test_flow_run_convenience_and_validation_errors() -> None:
    flow = _support_flow()
    result = flow.run(Ticket(text="refund"))
    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "approve: refund"

    incomplete = Flow(name="incomplete")

    @incomplete.node
    def only(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text)

    with pytest.raises(ValueError, match="needs start"):
        incomplete.compile()
    with pytest.raises(ValueError, match="needs finish"):
        incomplete.start(only).compile()


def test_node_group_shares_wake_policy_and_commit() -> None:
    flow = Flow(name="parallel")

    def uppercase(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text.upper())

    def exclaim(ticket: Ticket) -> Artifact[Reply]:
        return Artifact(
            Reply(text=ticket.text + "!"),
            id=f"exclaim:{ticket.text}",
        )

    group = flow.node_group(
        [uppercase, exclaim],
        name="both",
        retry=RetryPolicy(max_attempts=2),
        timeout=10,
    )
    assert isinstance(group, NodeGroup)
    assert [node.name for node in group.nodes] == ["uppercase", "exclaim"]
    flow.start(uppercase).finish(exclaim)

    result = flow.run(Ticket(text="hi"))
    replies = result.context.list_artifacts(Reply)
    assert {r.data.text for r in replies} == {"HI", "hi!"}
    assert result.context.get("exclaim:hi") is not None
    # Both nodes belong to one scheduling unit with the shared policy.
    assert len(flow.pipeline.groups) == 1
    assert flow.pipeline.groups[0].retry == RetryPolicy(max_attempts=2)


def test_flow_carries_human_outbox_linked_and_deleted_results() -> None:
    flow = Flow(name="complete", allow_cycles=True)

    @flow.node
    def ask(ticket: Ticket) -> Human[Approval]:
        return Human("Approve?", kind="approval", id=f"ask:{ticket.text}")

    @flow.node
    def finish(
        approval: Approval,
        old: Artifact[Reply] | None,
    ) -> tuple[Linked[Reply], Outbox[Email], Deleted[Reply] | None] | None:
        if old is None:
            return None
        return (
            Linked(
                Reply(text=f"{approval.approved}:{approval.note}"),
                links=[("reviewed_by", old)],
            ),
            Outbox(
                Email(to="ada@example.com", subject="Decision", body="done"),
                kind="email",
                idempotency_key=f"email:{old.id}",
            ),
            Deleted(old, reason="superseded"),
        )

    flow.start(ask).finish(finish, answer=Reply)
    app = flow.compile()
    context = Context()
    context.create(Ticket(text="t1"), id="ticket:1")
    context.create(Reply(text="old"), id="old:1")

    asyncio.run(app.runtime(context).arun())
    pending = context.get("ask:t1")
    assert isinstance(pending.data, PendingQuestion)

    context.resume("ask:t1", Approval(approved=True, note="ok"))
    asyncio.run(app.runtime(context, dispatcher=_noop).arun())

    assert context.get("old:1") is None
    new_reply = context.latest(Reply)
    assert new_reply is not None and new_reply.data.text == "True:ok"
    assert context.latest(Deletion) is not None
    assert context.latest(PendingAction) is not None
    assert any(
        rel.relation == "reviewed_by"
        for rel in context.relations(source_id=new_reply.id)
    )


async def _noop(ctx: Context, action: Artifact[PendingAction]) -> None:
    return None


def test_flow_branch_routes_by_typed_artifact_field() -> None:
    flow = Flow(name="branch")

    @flow.node
    def classify(ticket: Ticket) -> Check:
        refund = "refund" in ticket.text
        return Check(topic="refund" if refund else "other", covered=refund)

    def approve(check: Check) -> Reply:
        return Reply(text="approved")

    def escalate(check: Check) -> Reply:
        return Reply(text="escalated")

    flow.branch(
        on=Check,
        key=lambda check: check.topic,
        cases={"refund": [approve], "other": [escalate]},
    )
    flow.start(classify).finish(approve)

    app = flow.compile()
    refund = app.run(Ticket(text="refund please")).latest(Reply)
    other = app.run(Ticket(text="question")).latest(Reply)
    assert refund is not None and refund.data.text == "approved"
    assert other is not None and other.data.text == "escalated"


def test_flow_stage_builds_staged_schedule() -> None:
    flow = Flow(name="staged")

    with flow.stage("collect"):

        @flow.node
        def check(ticket: Ticket) -> Check:
            return Check(topic="refund", covered=True)

    with flow.stage("answer"):

        @flow.node
        def reply(check: Check) -> Reply:
            return Reply(text=check.topic)

    flow.start(check).finish(reply)
    app = flow.compile()
    assert isinstance(app.pipeline.turn_schedule, StagedSchedule)
    result = app.run(Ticket(text="refund"))
    assert result.latest(Reply) is not None


def test_flow_include_accepts_base_nodes_and_recipe_fragments() -> None:
    flow = Flow(name="included")

    class Recipe:
        name = "support"
        nodes: list[BaseNode] = []

        def flow_groups(self, *, name: str) -> list[BaseNode]:
            def check(ticket: Ticket) -> Check:
                return Check(topic="refund", covered=True)

            def reply(check: Check) -> Reply:
                return Reply(text=check.topic)

            self.nodes = [
                BaseNode.from_callable(check),
                BaseNode.from_callable(reply),
            ]
            return list(self.nodes)

    recipe = Recipe()
    flow.include(recipe)
    flow.start(recipe.nodes[0]).finish(recipe.nodes[1])

    result = flow.run(Ticket(text="refund"))
    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "refund"


def test_flow_include_rejects_non_node_members() -> None:
    flow = Flow(name="bad-include")
    with pytest.raises(TypeError, match="Flow.include expects"):
        flow.include(object())


def test_flow_node_accepts_base_node_recipe_with_explicit_wake() -> None:
    @tool
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    flow = Flow(name="tool-flow")
    tool_node = ToolUse("Use tools when needed.", [add], mode="json")
    flow.node(tool_node, on=Ticket)

    @flow.node
    def reply(answer: ToolAnswer) -> Reply:
        return Reply(text=answer.text)

    flow.start(tool_node, seed=Ticket).finish(reply)
    app = flow.compile(
        resources=RuntimeResources(
            llm=FakeLLM('{"type":"answer","text":"tool flow done"}')
        )
    )
    result = app.run(Ticket(text="hi"))
    out = result.latest(Reply)
    assert out is not None and out.data.text == "tool flow done"


def test_tool_use_group_exposes_node_groups_for_flow() -> None:
    @tool
    def echo(text: str) -> str:
        """Echo text."""
        return text

    group = ToolUseGroup(
        name="echo",
        system="Use echo.",
        tools=[echo],
    )
    groups = group.flow_groups(name="echo", consumes=Ticket)
    assert groups
    assert all(isinstance(item, NodeGroup) for item in groups)
    assert all(isinstance(member, BaseNode) for item in groups for member in item.nodes)


def test_flow_include_runs_a_migrated_composite_recipe() -> None:
    class Goal(BaseModel):
        text: str

    class PlanStep(BaseModel):
        goal: str = ""
        index: int = 0
        instruction: str = ""

    class StepResult(BaseModel):
        goal: str = ""
        index: int = 0
        output: str = ""

    class FinalAnswer(BaseModel):
        goal: str = ""
        text: str = ""

    class PE(PlanExecute[Goal, PlanStep, StepResult, FinalAnswer]):
        goal_type = Goal
        step_type = PlanStep
        result_type = StepResult
        final_type = FinalAnswer

        async def plan(self, context, goal):
            return [PlanStep(instruction=f"do {goal.data.text}")]

        async def execute_step(self, context, step, history):
            return StepResult(output=step.data.instruction.upper())

        async def finish(self, context, goal, results):
            return FinalAnswer(text=results[-1].data.output)

    flow = Flow(name="plan")
    groups = flow.include(PE())
    assert [g.name for g in groups] == [
        "recipe:planner",
        "recipe:executor",
        "recipe:finisher",
    ]
    flow.start(groups[0].nodes[0], seed=Goal).finish(groups[-1].nodes[0])
    result = flow.run(Goal(text="ship"))

    final = result.latest(FinalAnswer)
    assert final is not None and final.data.text == "DO SHIP"


def test_flow_node_can_inject_context_and_progress() -> None:
    flow = Flow(name="injected")
    seen: list[str] = []

    @flow.node(name="decorated")
    def check(ticket: Ticket, context: Context, progress: Progress) -> Check:
        assert context.resources is not None
        seen.append(ticket.text)
        progress("checking")
        return Check(topic="refund", covered=True)

    @flow.node(on=Check)
    def reply(check: Check) -> Reply:
        return Reply(text=check.topic)

    flow.start(check).finish(reply)
    assert flow.groups[0].name == "decorated"
    result = flow.run(Ticket(text="refund"))
    assert seen == ["refund"]
    out = result.latest(Reply)
    assert out is not None and out.data.text == "refund"


def test_flow_extra_contract_types_are_reported() -> None:
    flow = Flow(name="extra", extra_seed_types=[Target], extra_terminal_types=[Check])

    def make_reply(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text)

    flow.node(make_reply, on=Ticket)
    flow.start(make_reply, seed=Ticket).finish(make_reply)
    assert flow.seed_types == (Ticket, Target)
    assert flow.terminal_types == (Reply, Check)


def test_flow_traces_use_group_names_and_keep_columns(tmp_path) -> None:
    flow = Flow(name="traced")

    @flow.node(name="check")
    def check_policy(ticket: Ticket) -> Check:
        return Check(topic="refund", covered="refund" in ticket.text)

    @flow.node(name="reply")
    def draft(check: Check) -> Reply:
        return Reply(text=check.topic)

    flow.start(check_policy).finish(draft)
    store = TraceStore(str(tmp_path / "traces.db"))
    app = flow.compile(config=RunConfig(tracer=Tracer(store=store)))
    result = app.run(Ticket(text="refund"))

    items = asyncio.run(store.query())["items"]
    assert len(items) == 1
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    agents = [span.agent for span in trace.spans]
    assert agents == ["check", "reply"]
    assert any(w.op_type == "create" for span in trace.spans for w in span.writes)
    assert result.latest(Reply) is not None


def test_flow_works_directly_with_chat_and_daemon_adapters() -> None:
    flow = _support_flow()
    chat = Chat(flow, store=SessionStore(InMemoryKVBackend()))
    assert isinstance(chat, Chat)
    payload = asyncio.run(chat.invoke("refund", session_id="s1"))
    assert payload["reply"] == "approve: refund"

    daemon = Daemon(
        flow,
        seed_source=lambda _tick: Ticket(text="refund"),
        run_once=True,
        interval=0,
        install_signal_handlers=False,
    )
    assert asyncio.run(daemon.serve()) == 1
