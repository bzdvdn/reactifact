"""Experimental function-first node authoring on Pipeline.

These tests pin the prototype direction: plain typed callables are nodes,
start/finish infer the seed/answer contract, and edges/provenance are derived
from the signatures rather than written as Ensure/Emit/Edit/Relate.
"""

from __future__ import annotations

from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import (
    DERIVED_FROM,
    SUPPORTED_BY,
    Artifact,
    Context,
    Deleted,
    Deletion,
    Human,
    Linked,
    Outbox,
    PendingAction,
    PendingQuestion,
)
from reactifact._pipeline import Pipeline
from reactifact._step import Ensure, Select


class Ticket(BaseModel):
    text: str
    status: str = "open"
    email: str = "ada@example.com"


class PolicyCheck(BaseModel):
    topic: str
    covered: bool


class Decision(BaseModel):
    verdict: str
    reason: str


class Reply(BaseModel):
    text: str


class Extra(BaseModel):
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


class Formatter:
    """A stateful callable class used as a node instance / bound method."""

    def __init__(self, suffix: str = "!") -> None:
        self.suffix = suffix

    def __call__(self, check: PolicyCheck) -> Decision:
        return Decision(
            verdict="approved" if check.covered else "escalated",
            reason=check.topic,
        )

    def format_reply(self, decision: Decision) -> Reply:
        return Reply(text=f"{decision.verdict}{self.suffix}")


def _support_flow() -> Pipeline:
    pipeline = Pipeline(name="support")

    @pipeline.node
    def check_policy(ticket: Ticket) -> PolicyCheck:
        covered = "refund" in ticket.text.lower()
        return PolicyCheck(topic="refund" if covered else "other", covered=covered)

    @pipeline.node
    def decide(check: PolicyCheck) -> Decision:
        if check.covered:
            return Decision(verdict="approve", reason="policy covers it")
        return Decision(verdict="escalate", reason="needs review")

    @pipeline.node
    def draft_reply(decision: Decision, ticket: Ticket) -> Reply:
        return Reply(text=f"{decision.verdict}: {ticket.text}")

    pipeline.start(check_policy).finish(draft_reply)
    return pipeline


def test_plain_typed_functions_form_a_flow_without_step_or_group() -> None:
    pipeline = _support_flow()

    assert pipeline.seed_type is Ticket
    assert pipeline.answer_type is Reply
    assert [group.name for group in pipeline.groups] == [
        "check_policy",
        "decide",
        "draft_reply",
    ]

    app = pipeline.to_application()
    result = app.run(Ticket(text="I need a refund"))

    assert result.outcome.value == "completed"
    reply = result.latest(Reply)
    decision = result.latest(Decision)
    assert reply is not None and decision is not None
    assert reply.data.text == "approve: I need a refund"

    # The node returns a model directly: provenance was derived from its inputs.
    related = {
        item.data_type.rsplit(".", 1)[-1]
        for item in result.context.related(reply.id, DERIVED_FROM)
    }
    assert {"Decision", "Ticket"} <= related


def test_edges_and_provenance_are_derived_from_node_types() -> None:
    pipeline = _support_flow()
    artifacts = {item.name: item for item in pipeline.wiring().artifacts}

    assert artifacts["PolicyCheck"].produced_by == ("check_policy",)
    assert artifacts["PolicyCheck"].consumed_by == ("decide",)
    assert artifacts["Decision"].produced_by == ("decide",)
    assert artifacts["Decision"].consumed_by == ("draft_reply",)
    assert artifacts["Reply"].terminal is True
    mermaid = pipeline.mermaid()
    assert "PolicyCheck" in mermaid and "Decision" in mermaid and "Reply" in mermaid


def test_start_and_finish_infer_seed_and_answer_types() -> None:
    app = _support_flow().to_application()

    with pytest.raises(TypeError, match="expects a Ticket seed, got Decision"):
        app.run(Decision(verdict="approve", reason="wrong seed"))


def test_callable_instance_and_bound_method_are_valid_nodes() -> None:
    formatter = Formatter("!")
    pipeline = Pipeline(name="callable")
    assert pipeline.node(formatter) is formatter
    assert pipeline.node(formatter.format_reply) == formatter.format_reply
    pipeline.start(formatter).finish(formatter.format_reply)

    assert pipeline.seed_type is PolicyCheck
    assert pipeline.answer_type is Reply
    result = pipeline.to_application().run(PolicyCheck(topic="refund", covered=True))
    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "approved!"


def test_bare_class_is_rejected_with_actionable_message() -> None:
    pipeline = Pipeline(name="class-rejected")
    with pytest.raises(TypeError, match="not a class"):
        pipeline.node(Formatter)


def test_return_instructions_are_not_part_of_node_api() -> None:
    pipeline = Pipeline(name="instructions")

    def ensured(ticket: Ticket) -> Ensure[PolicyCheck]:
        return Ensure(
            PolicyCheck(topic="x", covered=True),
            id=f"check:{ticket.text}",
        )

    with pytest.raises(TypeError, match="return instructions"):
        pipeline.node(ensured)


def test_nodes_need_a_declared_output_and_typed_artifact_input() -> None:
    pipeline = Pipeline(name="validation")

    def no_return(ticket: Ticket):
        return PolicyCheck(topic="x", covered=True)

    def none_return(ticket: Ticket) -> None:
        return None

    def no_input() -> PolicyCheck:
        return PolicyCheck(topic="x", covered=True)

    with pytest.raises(TypeError, match="needs a return annotation"):
        pipeline.node(no_return)
    with pytest.raises(TypeError, match="must return a Pydantic artifact model"):
        pipeline.node(none_return)
    with pytest.raises(TypeError, match="no typed artifact input"):
        pipeline.node(no_input)


def test_missing_start_is_reported_before_application() -> None:
    pipeline = Pipeline(name="incomplete")

    @pipeline.node
    def policy(ticket: Ticket) -> PolicyCheck:
        return PolicyCheck(topic="x", covered=True)

    with pytest.raises(ValueError, match="call start"):
        pipeline.to_application()


def test_select_filters_choose_which_typed_artifact_closes_an_edge() -> None:
    pipeline = Pipeline(name="select")

    @pipeline.node
    def policy(ticket: Ticket) -> PolicyCheck:
        return PolicyCheck(topic="refund", covered=True)

    @pipeline.node
    def other(ticket: Ticket) -> PolicyCheck:
        return PolicyCheck(topic="other", covered=False)

    @pipeline.node
    def decide(
        check: Annotated[PolicyCheck, Select.by_field("topic", "refund")],
    ) -> Decision:
        return Decision(verdict="approve" if check.covered else "escalate", reason="x")

    pipeline.start(policy).finish(decide)
    result = pipeline.to_application().run(Ticket(text="refund"))

    decision = result.latest(Decision)
    assert decision is not None and decision.data.verdict == "approve"


def test_start_and_finish_accept_explicit_types_when_ambiguous() -> None:
    pipeline = Pipeline(name="ambiguous")

    @pipeline.node
    def start_both(ticket: Ticket, extra: Extra) -> PolicyCheck:
        return PolicyCheck(topic="x", covered=True)

    @pipeline.node
    def finish_many(check: PolicyCheck) -> tuple[Decision, Reply]:
        return (
            Decision(verdict="ok", reason="x"),
            Reply(text="done"),
        )

    with pytest.raises(TypeError, match="cannot infer one seed type"):
        pipeline.start(start_both)
    pipeline.start(start_both, seed=Ticket)
    with pytest.raises(TypeError, match="cannot infer one answer type"):
        pipeline.finish(finish_many)
    pipeline.finish(finish_many, answer=Reply)
    assert pipeline.seed_type is Ticket
    assert pipeline.answer_type is Reply


def test_custom_id_and_artifact_update_round_trip() -> None:
    pipeline = Pipeline(name="explicit-id")

    @pipeline.node
    def make_answer(question: Ticket) -> Artifact[Reply]:
        return Artifact(
            Reply(text=question.text.upper()),
            id=f"reply:{question.text}",
        )

    pipeline.start(make_answer).finish(make_answer)
    result = pipeline.to_application().run(Ticket(text="custom"))
    reply = result.latest(Reply)
    assert reply is not None
    assert reply.id == "reply:custom"
    assert reply.data.text == "CUSTOM"


def test_returning_an_existing_artifact_id_updates_the_same_artifact() -> None:
    pipeline = Pipeline(name="update", allow_cycles=True)

    @pipeline.node
    def revise(ticket: Artifact[Ticket]) -> Artifact[Ticket] | None:
        if ticket.data.status == "closed":
            return None
        return Artifact(
            Ticket(text=ticket.data.text, status="closed"),
            id=ticket.id,
        )

    pipeline.start(revise).finish(revise)
    app = pipeline.to_application()
    result = app.run(Artifact(Ticket(text="order", status="open"), id="ticket:1"))

    updated = result.latest(Ticket)
    assert updated is not None
    assert updated.id == "ticket:1"
    assert updated.version == 1
    assert updated.data.status == "closed"


def test_custom_provenance_relation_is_read_from_parameter_annotation() -> None:
    pipeline = Pipeline(name="relation")

    @pipeline.node
    def make_doc(question: Ticket) -> PolicyCheck:
        return PolicyCheck(topic=question.text, covered=True)

    @pipeline.node
    def answer(
        question: Ticket,
        check: Annotated[PolicyCheck, SUPPORTED_BY],
    ) -> Reply:
        return Reply(text=check.topic)

    pipeline.start(make_doc).finish(answer)
    result = pipeline.to_application().run(Ticket(text="refund"))

    reply = result.latest(Reply)
    assert reply is not None
    assert [
        item.data_type.rsplit(".", 1)[-1]
        for item in result.context.related(reply.id, SUPPORTED_BY)
    ] == ["PolicyCheck"]
    assert [
        item.data_type.rsplit(".", 1)[-1]
        for item in result.context.related(reply.id, DERIVED_FROM)
    ] == ["Ticket"]


def test_linked_adds_explicit_dynamic_links() -> None:
    pipeline = Pipeline(name="linked")

    @pipeline.node
    def make_doc(ticket: Ticket) -> Artifact[PolicyCheck]:
        return Artifact(
            PolicyCheck(topic=ticket.text, covered=True),
            id=f"check:{ticket.text}",
        )

    @pipeline.node
    def answer(
        check: Artifact[PolicyCheck],
    ) -> Linked[Reply]:
        return Linked(
            Reply(text=check.data.topic),
            links=[(SUPPORTED_BY, check)],
        )

    pipeline.start(make_doc).finish(answer)
    result = pipeline.to_application().run(Ticket(text="refund"))

    reply = result.latest(Reply)
    assert reply is not None
    assert [item.id for item in result.context.related(reply.id, SUPPORTED_BY)] == [
        "check:refund"
    ]


def test_node_level_provenance_sets_default_and_parameter_overrides() -> None:
    pipeline = Pipeline(name="node-provenance")

    @pipeline.node(provenance=SUPPORTED_BY)
    def answer(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text)

    pipeline.start(answer).finish(answer)
    result = pipeline.to_application().run(Ticket(text="hello"))

    reply = result.latest(Reply)
    assert reply is not None
    assert len(result.context.related(reply.id, SUPPORTED_BY)) == 1
    assert result.context.related(reply.id, DERIVED_FROM) == []


def test_node_provenance_none_disables_default_links_but_not_linked() -> None:
    pipeline = Pipeline(name="no-auto-provenance")

    @pipeline.node(provenance=None)
    def answer(ticket: Artifact[Ticket]) -> Linked[Reply]:
        return Linked(
            Reply(text=ticket.data.text),
            links=[("reviewed_by", ticket)],
        )

    pipeline.start(answer).finish(answer)
    result = pipeline.to_application().run(Ticket(text="hello"))

    reply = result.latest(Reply)
    assert reply is not None
    assert result.context.related(reply.id, DERIVED_FROM) == []
    assert (
        result.context.related(reply.id, "reviewed_by")
        == [result.context.get(reply.id)]
        or len(result.context.related(reply.id, "reviewed_by")) == 1
    )


def test_selects_mapping_narrows_a_parameter_without_annotated() -> None:
    pipeline = Pipeline(name="selects")

    @pipeline.node
    def make(ticket: Ticket) -> PolicyCheck:
        return PolicyCheck(topic=ticket.text, covered=True)

    @pipeline.node(
        selects={
            "check": Select[PolicyCheck].by_field("topic", "refund"),
        }
    )
    def answer(check: PolicyCheck) -> Reply:
        return Reply(text=f"{check.topic}:{check.covered}")

    pipeline.start(make).finish(answer)
    result = pipeline.to_application().run(Ticket(text="refund"))

    reply = result.latest(Reply)
    assert reply is not None and reply.data.text == "refund:True"


def test_outbox_intent_is_created_once_and_dispatched() -> None:
    import asyncio

    pipeline = Pipeline(name="outbox")

    @pipeline.node
    def make_reply(ticket: Ticket) -> Artifact[Reply]:
        return Artifact(Reply(text=ticket.text), id=f"reply:{ticket.text}")

    @pipeline.node
    def notify(reply: Reply, ticket: Ticket) -> Outbox[Email]:
        return Outbox(
            Email(to=ticket.email, subject="Receipt", body=reply.text),
            kind="email",
            idempotency_key=f"email:{ticket.text}",
        )

    pipeline.start(make_reply).finish(notify)
    app = pipeline.to_application()
    context = Context()
    context.create(Ticket(text="order-42", email="ada@example.com"), id="ticket:1")
    sent: list[tuple[str, dict[str, object]]] = []

    async def dispatch(ctx: Context, action: Artifact[PendingAction]) -> None:
        sent.append((action.data.kind, action.data.payload))

    asyncio.run(app.runtime(context, dispatcher=dispatch).arun())
    action = context.get("action:email:order-42")
    assert action is not None
    assert action.data.kind == "email"
    assert action.data.payload == {
        "to": "ada@example.com",
        "subject": "Receipt",
        "body": "order-42",
    }
    assert action.data.status == "dispatched"
    assert sent == [
        (
            "email",
            {
                "to": "ada@example.com",
                "subject": "Receipt",
                "body": "order-42",
            },
        )
    ]

    # Re-arming the same pipeline re-derives the same intent id: create_once
    # keeps it dispatched and does not send a second time.
    context.update("ticket:1", Ticket(text="order-42", email="ada@example.com"))
    asyncio.run(app.runtime(context, dispatcher=dispatch).arun())
    assert context.get("action:email:order-42").data.status == "dispatched"
    assert len(sent) == 1


def test_human_question_resumes_into_typed_answer_artifact() -> None:
    import asyncio

    pipeline = Pipeline(name="hitl")

    @pipeline.node
    def ask(ticket: Ticket) -> Human[Approval]:
        return Human(
            "Approve this ticket?",
            kind="approval",
            notes={"ticket": ticket.text},
            id=f"ask:{ticket.text}",
        )

    @pipeline.node
    def finish(approval: Approval) -> Reply:
        return Reply(text=f"{approval.approved}:{approval.note}")

    pipeline.start(ask).finish(finish)
    app = pipeline.to_application()
    context = Context()
    context.create(Ticket(text="t1"), id="ticket:1")
    asyncio.run(app.runtime(context).arun())

    pending = context.get("ask:t1")
    assert isinstance(pending.data, PendingQuestion)
    assert pending.data.answered is False
    assert pending.data.resolution_schema is not None
    assert context.latest(Reply) is None

    context.resume("ask:t1", Approval(approved=True, note="ok"))
    asyncio.run(app.runtime(context).arun())

    answer = context.latest(Approval)
    reply = context.latest(Reply)
    assert answer is not None and answer.id == "human:ask:t1"
    assert reply is not None and reply.data.text == "True:ok"
    related = {item.id for item in context.related(answer.id, DERIVED_FROM)}
    assert "ask:t1" in related


def test_human_question_rerun_does_not_clobber_answer() -> None:
    import asyncio

    pipeline = Pipeline(name="hitl-rerun")

    @pipeline.node
    def ask(ticket: Ticket) -> Human[Approval]:
        return Human("Approve?", id="ask:1")

    @pipeline.node
    def finish(approval: Approval) -> Reply:
        return Reply(text=str(approval.approved))

    pipeline.start(ask).finish(finish)
    app = pipeline.to_application()
    context = Context()
    context.create(Ticket(text="t1"), id="ticket:1")
    asyncio.run(app.runtime(context).arun())
    context.resume("ask:1", Approval(approved=True))
    asyncio.run(app.runtime(context).arun())
    assert context.get("ask:1").data.answered is True

    # Re-trigger ask; its Human id already exists as create_once, so the
    # answered PendingQuestion must not be reset to unanswered.
    context.update("ticket:1", Ticket(text="t1", status="open"))
    asyncio.run(app.runtime(context).arun())
    pending = context.get("ask:1")
    assert isinstance(pending.data, PendingQuestion)
    assert pending.data.answered is True
    assert context.latest(Reply) is not None


def test_parameter_marker_overrides_node_level_provenance() -> None:
    pipeline = Pipeline(name="param-override")

    @pipeline.node(provenance=SUPPORTED_BY)
    def answer(
        ticket: Annotated[Ticket, DERIVED_FROM],
    ) -> Reply:
        return Reply(text=ticket.text)

    pipeline.start(answer).finish(answer)
    result = pipeline.to_application().run(Ticket(text="hello"))
    reply = result.latest(Reply)
    assert reply is not None
    assert len(result.context.related(reply.id, DERIVED_FROM)) == 1
    assert result.context.related(reply.id, SUPPORTED_BY) == []


def test_deleted_removes_target_and_records_marker_and_provenance() -> None:
    import asyncio

    pipeline = Pipeline(name="delete", extra_seed_types=(Target,))

    @pipeline.node
    def cleanup(
        ticket: Ticket,
        target: Artifact[Target] | None,
    ) -> Deleted[Target] | None:
        if target is None:
            return None
        return Deleted(target, reason="superseded")

    pipeline.start(cleanup).finish(cleanup)
    assert pipeline.groups[0].steps[0].deletes == (Target,)

    app = pipeline.to_application()
    context = Context()
    context.create(Ticket(text="t1"), id="ticket:1")
    context.create(Target(text="old"), id="target:1")
    context.link("target:1", str(DERIVED_FROM), "ticket:1")

    asyncio.run(app.runtime(context).arun())
    assert context.get("target:1") is None
    marker = context.latest(Deletion)
    assert marker is not None
    assert marker.id.startswith("deleted:target:1:0:")
    assert marker.data.artifact_id == "target:1"
    assert marker.data.artifact_type.endswith("Target")
    assert marker.data.version == 0
    assert marker.data.reason == "superseded"

    # The marker links to surviving causes, not to the deleted target.
    assert [a.id for a in context.related(marker.id, DERIVED_FROM)] == ["ticket:1"]
    # The deleted artifact's own provenance stays in the relation store.
    assert [a.id for a in context.related("target:1", DERIVED_FROM)] == ["ticket:1"]

    # Re-running after the target is gone is a no-op and does not duplicate
    # the marker or fail on the optional handle.
    context.update("ticket:1", Ticket(text="t2"))
    asyncio.run(app.runtime(context).arun())
    assert len(context.list_artifacts(Deletion)) == 1
    assert context.get("target:1") is None


def test_deleted_by_id_and_replacement_in_one_result() -> None:
    import asyncio

    pipeline = Pipeline(name="replace", extra_seed_types=(Target,))

    @pipeline.node
    def replace(
        ticket: Ticket,
        target: Artifact[Target] | None,
    ) -> tuple[Artifact[Ticket], Deleted[Target]] | None:
        if target is None:
            return None
        return (
            Artifact(Ticket(text=ticket.text.upper()), id="ticket:new"),
            Deleted("target:1", reason="replaced"),
        )

    pipeline.start(replace).finish(replace, answer=Ticket)
    context = Context()
    context.create(Ticket(text="old"), id="ticket:1")
    context.create(Target(text="old-target"), id="target:1")

    asyncio.run(pipeline.to_application().runtime(context).arun())
    assert context.get("target:1") is None
    replacement = context.get("ticket:new")
    assert replacement is not None and replacement.data.text == "OLD"
    marker = context.latest(Deletion)
    assert marker is not None and marker.data.reason == "replaced"
