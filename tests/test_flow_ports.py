"""Prototype typed-port Flow API."""

from __future__ import annotations

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import (
    Artifact,
    Context,
    Deleted,
    DeletionEvent,
    Flow,
    FlowStage,
    Injected,
    Port,
    ResourceKey,
    RuntimeResources,
    Unscoped,
    Updated,
)
from reactifact.providers import FakeLLM, LLMRequest, Message
from reactifact.runtime.errors import MissingResourceError
from reactifact.runtime.schedule import StagedSchedule
from reactifact.tools import tool
from reactifact.tracing import Tracer, TraceStore


class Ticket(BaseModel):
    text: str


class Check(BaseModel):
    topic: str = "refund"
    covered: bool


class Reply(BaseModel):
    text: str


class Other(BaseModel):
    text: str


class Trigger(BaseModel):
    text: str


class Job(BaseModel):
    text: str


class Report(BaseModel):
    text: str


class SeenCreated(BaseModel):
    count: int = 0


class SeenUpdated(BaseModel):
    count: int = 0


class SeenChanged(BaseModel):
    count: int = 0


class SeenDeleted(BaseModel):
    artifact_id: str


class OptionKey(ResourceKey[list[str]]):
    pass


OPTION_KEY = OptionKey("decision-tools")


class DiSettings(BaseModel):
    name: str = "default"


class ScopedQuestion(BaseModel):
    query_id: str
    text: str


class History(BaseModel):
    query_id: str
    text: str


class ScopedSeen(BaseModel):
    text: str


class UnscopedSeen(BaseModel):
    text: str


class LifecycleQuestion(BaseModel):
    text: str


class LifecycleFinal(BaseModel):
    text: str


def _di_answer(
    ticket: Ticket,
    settings: Injected[DiSettings] | None,
    tools: Annotated[list[str] | None, OPTION_KEY],
) -> Reply:
    settings_name = settings.name if settings is not None else "none"
    tool_text = ",".join(tools) if tools else "none"
    return Reply(text=f"{ticket.text}:{settings_name}:{tool_text}")


def _di_required(ticket: Ticket, settings: Injected[DiSettings]) -> Reply:
    return Reply(text=f"{ticket.text}:{settings.name}")


def _read_scoped(question: ScopedQuestion, history: History | None) -> ScopedSeen:
    return ScopedSeen(text=history.text if history else "none")


def _read_unscoped(
    question: ScopedQuestion,
    history: Annotated[History | None, Unscoped()],
) -> UnscopedSeen:
    return UnscopedSeen(text=history.text if history else "none")


def _lifecycle_normalize(question: LifecycleQuestion) -> LifecycleFinal:
    return LifecycleFinal(text=question.text)


def _lifecycle_enrich(final: LifecycleFinal) -> Updated[LifecycleFinal]:
    return Updated(LifecycleFinal(text=final.text + "!"), id="final")


def _lifecycle_cleanup(final: LifecycleFinal) -> Deleted[LifecycleFinal]:
    return Deleted("final")


class StageQuestion(BaseModel):
    text: str


class StageAnswer(BaseModel):
    text: str


def _stage_check(ticket: Ticket) -> Check:
    return Check(covered="refund" in ticket.text)


def _stage_reply(check: Check) -> Reply:
    return Reply(text=f"covered={check.covered}")


async def _stage_llm_reply(ticket: Ticket, context: Context) -> Reply:
    assert context.resources.llm is not None
    response = await context.resources.llm.complete(
        LLMRequest(messages=[Message.user(ticket.text)])
    )
    return Reply(text=response.text)


@tool
async def _stage_lookup(query: str) -> str:
    return query.upper()


async def _stage_tool_reply(ticket: Ticket, context: Context) -> Reply:
    del context
    output = await _stage_lookup.execute({"query": ticket.text})
    return Reply(text=output.text)


def test_typed_flow_explicit_ports_and_registry() -> None:
    flow = Flow("support")
    ticket = flow.input(Ticket)

    def check_policy(ticket: Ticket) -> Check:
        return Check(covered="refund" in ticket.text)

    def reply(check: Check, ticket: Ticket) -> Reply:
        return Reply(text=f"{check.covered}:{ticket.text}")

    check = flow.node(
        check_policy,
        inputs={"ticket": ticket},
        name="check",
    )
    out = flow.node(
        reply,
        inputs={"check": check, "ticket": ticket.readonly()},
        name="reply",
    )
    flow.output(out)

    assert [info.name for info in flow.types.descriptions()] == [
        "Ticket",
        "Check",
        "Reply",
    ]
    assert [group.name for group in flow.groups] == ["check", "reply"]

    result = flow.run(Ticket(text="refund"))
    answer = result.latest(Reply)
    assert answer is not None
    assert answer.data.text == "True:refund"


def test_typed_flow_rejects_wrong_port_types_and_cases() -> None:
    flow = Flow("invalid")
    ticket = flow.input(Ticket)

    def check_policy(ticket: Ticket) -> Check:
        return Check(covered=True)

    def reply(check: Check) -> Reply:
        return Reply(text=str(check.covered))

    check = flow.node(check_policy, inputs={"ticket": ticket}, name="check")
    with pytest.raises(TypeError, match="cannot connect"):
        flow.node(reply, inputs={"check": ticket}, name="reply")
    with pytest.raises(TypeError, match="cannot select"):
        check.case(Reply)


def test_typed_flow_union_branch_cases_are_typed_ports() -> None:
    flow = Flow("branch")
    message = flow.input(Trigger)

    def route(message: Trigger) -> Ticket | Other:
        return Ticket(text=message.text) if message.text else Other(text="other")

    def on_ticket(ticket: Ticket) -> Reply:
        return Reply(text=f"ticket:{ticket.text}")

    node = flow.node(route, inputs={"message": message}, name="route")
    ticket_case = node.case(Ticket)
    other_case = node.case(Other)
    assert isinstance(ticket_case, Port)
    assert isinstance(other_case, Port)
    with pytest.raises(TypeError, match="cannot select"):
        node.case(Reply)

    out = flow.node(on_ticket, inputs={"ticket": ticket_case}, name="on_ticket")
    flow.output(out)
    result = flow.run(Trigger(text="hello"))
    answer = result.latest(Reply)
    assert answer is not None and answer.data.text == "ticket:hello"


def test_typed_flow_any_of_binds_each_alternative() -> None:
    flow = Flow("anyof")
    ticket = flow.input(Ticket)

    def make_check(ticket: Ticket) -> Check:
        return Check(covered="refund" in ticket.text)

    def seen(check: Check) -> Reply:
        return Reply(text=str(check.covered))

    node = flow.node(make_check, inputs={"ticket": ticket}, name="make")
    checks = flow.any_of(node.created, node.updated)
    out = flow.node(seen, inputs={"check": checks}, name="seen")
    flow.output(out)
    result = flow.run(Ticket(text="refund"))
    answer = result.latest(Reply)
    assert answer is not None and answer.data.text == "True"


def test_typed_flow_lifecycle_event_ports() -> None:
    flow = Flow("events")
    job = flow.input(Job)

    def create_report(job: Job) -> Report:
        return Report(text=job.text)

    create = flow.node(create_report, inputs={"job": job}, name="create")

    def update_report(report: Artifact[Report]) -> Artifact[Report]:
        return Artifact(Report(text=report.data.text + "!"), id=report.id)

    update = flow.node(
        update_report,
        inputs={"report": create.created},
        name="update",
    )

    def seen_created(report: Artifact[Report]) -> SeenCreated:
        return SeenCreated(count=1)

    def seen_updated(report: Artifact[Report]) -> SeenUpdated:
        return SeenUpdated(count=1)

    def seen_changed(report: Artifact[Report]) -> SeenChanged:
        return SeenChanged(count=1)

    created = flow.node(seen_created, inputs={"report": create.created}, name="c")
    updated = flow.node(seen_updated, inputs={"report": update.updated}, name="u")
    changed = flow.node(seen_changed, inputs={"report": update.changed}, name="ch")
    flow.output(created).output(updated).output(changed)

    result = flow.run(Job(text="hi"))
    assert len(result.context.list_artifacts(SeenCreated)) == 1
    assert len(result.context.list_artifacts(SeenUpdated)) == 1
    assert len(result.context.list_artifacts(SeenChanged)) == 1
    report = result.context.latest(Report)
    assert report is not None and report.data.text == "hi!"


def test_typed_flow_deleted_port_requires_deletion_event_type() -> None:
    flow = Flow("deleted")
    job = flow.input(Job)

    def make_report(job: Job) -> Report:
        return Report(text=job.text)

    def cleanup(event: DeletionEvent[Report]) -> SeenDeleted:
        return SeenDeleted(artifact_id=event.artifact_id)

    report = flow.node(make_report, inputs={"job": job}, name="report")
    with pytest.raises(TypeError, match="cannot connect"):
        flow.node(cleanup, inputs={"event": report.created}, name="bad")

    deleted = report.deleted
    assert deleted.event == "deleted"
    assert deleted.model == DeletionEvent[Report]

    good_flow = Flow("good-deleted")
    good_job = good_flow.input(Job)
    good_report = good_flow.node(make_report, inputs={"job": good_job}, name="report")
    good = good_flow.node(
        cleanup, inputs={"event": good_report.deleted}, name="cleanup"
    )
    good_flow.output(good)
    with pytest.raises(NotImplementedError, match="deleted"):
        good_flow.compile()


def test_typed_flow_connect_binds_typed_input_port() -> None:
    flow = Flow("connect")
    ticket = flow.input(Ticket)

    def reply(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text.upper())

    out = flow.node(reply, name="reply")
    flow.connect(ticket, out.in_(Ticket))
    flow.output(out)
    result = flow.run(Ticket(text="hello"))
    answer = result.latest(Reply)
    assert answer is not None and answer.data.text == "HELLO"


def test_typed_flow_traces_use_group_names_and_keep_columns(tmp_path) -> None:
    from reactifact.config import RunConfig
    from reactifact.tracing import Tracer, TraceStore

    flow = Flow("traced")

    def check_policy(ticket: Ticket) -> Check:
        return Check(covered="refund" in ticket.text)

    def draft(check: Check) -> Reply:
        return Reply(text=check.topic)

    ticket = flow.input(Ticket)
    check = flow.node(
        check_policy,
        inputs={"ticket": ticket},
        name="check",
    )
    reply = flow.node(draft, inputs={"check": check}, name="reply")
    flow.output(reply)

    store = TraceStore(str(tmp_path / "traces.db"))
    app = flow.compile(config=RunConfig(tracer=Tracer(store=store)))
    result = app.run(Ticket(text="refund"))

    items = asyncio.run(store.query())["items"]
    assert len(items) == 1
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    assert [span.agent for span in trace.spans] == ["check", "reply"]
    assert result.latest(Reply) is not None


def test_typed_flow_works_with_chat_and_daemon_adapters() -> None:
    from reactifact import Chat, Daemon
    from reactifact.checkpoints import InMemoryKVBackend
    from reactifact.session import SessionStore

    flow = Flow("support")

    def decide(ticket: Ticket) -> Reply:
        return Reply(text=f"approve: {ticket.text}")

    ticket = flow.input(Ticket)
    reply = flow.node(decide, inputs={"ticket": ticket}, name="decide")
    flow.output(reply)

    chat = Chat(flow, store=SessionStore(InMemoryKVBackend()))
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


def test_typed_flow_compiles_to_native_compiled_groups() -> None:
    from reactifact.flow.compiled import CompiledFlow, CompiledGroup, CompiledNode

    flow = Flow("native")
    ticket = flow.input(Ticket)

    def check_policy(ticket: Ticket) -> Check:
        return Check(covered="refund" in ticket.text)

    out = flow.node(check_policy, inputs={"ticket": ticket}, name="check")
    flow.output(out)

    compiled = flow.pipeline
    assert isinstance(compiled, CompiledFlow)
    assert all(isinstance(group, CompiledGroup) for group in flow.groups)
    group = flow.groups[0]
    assert isinstance(group.steps[0], CompiledNode)
    result = flow.run(Ticket(text="refund"))
    assert result.latest(Check) is not None


def test_typed_flow_di_optional_resources_and_public_unscoped_marker() -> None:
    flow = Flow("di")
    ticket = flow.input(Ticket)
    out = flow.node(_di_answer, inputs={"ticket": ticket}, name="answer")
    flow.output(out)

    # Missing optional injected pydantic model and optional annotated key -> None.
    assert flow.run(Ticket(text="refund")).latest(Reply).data.text == "refund:none:none"  # type: ignore[union-attr]

    resources = RuntimeResources()
    resources.register(DiSettings, DiSettings(name="configured"))
    resources.register(OPTION_KEY, ["lookup"])
    result = flow.run(Ticket(text="refund"), resources=resources)
    assert result.latest(Reply).data.text == "refund:configured:lookup"  # type: ignore[union-attr]

    req_flow = Flow("required-di")
    req_ticket = req_flow.input(Ticket)
    req_out = req_flow.node(
        _di_required, inputs={"ticket": req_ticket}, name="required"
    )
    req_flow.output(req_out)
    with pytest.raises(MissingResourceError, match="DiSettings"):
        req_flow.run(Ticket(text="refund"))

    scope_flow = Flow("scope")
    question = scope_flow.input(ScopedQuestion)
    scoped = scope_flow.node(
        _read_scoped,
        inputs={"question": question},
        scope="query_id",
        name="scoped",
    )
    unscoped = scope_flow.node(
        _read_unscoped,
        inputs={"question": question},
        scope="query_id",
        name="unscoped",
    )
    scope_flow.output(scoped).output(unscoped)
    specs = {g.name: g.steps[0].input_specs() for g in scope_flow.groups}
    assert any(spec.unscoped for spec in specs["unscoped"])
    assert not any(spec.unscoped for spec in specs["scoped"])

    ctx = Context()
    ctx.create(History(query_id="old", text="from-old-scope"))
    ctx.create(ScopedQuestion(query_id="new", text="hi"))
    asyncio.run(scope_flow.compile(validate=False).runtime(ctx).arun())
    assert ctx.latest(ScopedSeen).data.text == "none"  # type: ignore[union-attr]
    assert ctx.latest(UnscopedSeen).data.text == "from-old-scope"  # type: ignore[union-attr]


def test_flow_compiled_snapshot_is_stable_and_invalidates_on_mutation() -> None:
    flow = Flow("cache")
    ticket = flow.input(Ticket)

    def check_policy(ticket: Ticket) -> Check:
        return Check(covered="refund" in ticket.text)

    check = flow.node(check_policy, inputs={"ticket": ticket}, name="check")
    flow.output(check)

    assert flow.pipeline is flow.pipeline
    first_groups = flow.groups
    assert first_groups is flow.groups
    assert first_groups[0] is flow.groups[0]
    first_pipeline = flow.pipeline

    app = flow.compile()
    assert app.pipeline is first_pipeline

    def extra(ticket: Ticket) -> Reply:
        return Reply(text=ticket.text)

    flow.node(extra, inputs={"ticket": ticket}, name="extra")
    second_pipeline = flow.pipeline
    second_groups = flow.groups
    assert second_pipeline is not first_pipeline
    assert second_groups is not first_groups
    assert app.pipeline is first_pipeline
    assert flow.pipeline is second_pipeline
    assert [group.name for group in second_groups] == ["check", "extra"]

    # Connecting a new binding invalidates the snapshot too.
    other = Flow("connect-cache")
    left = other.input(Ticket)
    right = other.node(check_policy, inputs={"ticket": left}, name="check")
    before_connect = other.pipeline
    other.connect(left.created, right.in_(Ticket, param="ticket"))
    assert other.pipeline is not before_connect


def test_validator_tracks_lifecycle_events_and_builtin_deletion_terminal() -> None:
    enrich_flow = Flow("enrich")
    q = enrich_flow.input(LifecycleQuestion)
    normalize_node = enrich_flow.node(
        _lifecycle_normalize, inputs={"question": q}, name="normalize"
    )
    enrich_node = enrich_flow.node(
        _lifecycle_enrich,
        inputs={"final": normalize_node.created},
        name="enrich",
    )
    enrich_flow.output(enrich_node)
    report = enrich_flow.validate()
    assert not [
        issue for issue in report.issues if issue.code in {"cycle", "self_wake"}
    ]

    # A real updated -> updated loop is still reported.
    cycle_flow = Flow("cycle")
    q2 = cycle_flow.input(LifecycleQuestion)
    norm2 = cycle_flow.node(
        _lifecycle_normalize, inputs={"question": q2}, name="normalize"
    )
    loop = cycle_flow.node(
        _lifecycle_enrich, inputs={"final": norm2.changed}, name="enrich"
    )
    cycle_flow.output(loop)
    assert "cycle" in {issue.code for issue in cycle_flow.validate().issues}

    # Deletion is a built-in terminal: cleanup does not need terminal=[Deletion].
    cleanup_flow = Flow("cleanup")
    q3 = cleanup_flow.input(LifecycleQuestion)
    norm3 = cleanup_flow.node(
        _lifecycle_normalize, inputs={"question": q3}, name="normalize"
    )
    cleanup_node = cleanup_flow.node(
        _lifecycle_cleanup,
        inputs={"final": norm3.created},
        name="cleanup",
    )
    cleanup_flow.output(norm3).output(cleanup_node)
    cleanup_report = cleanup_flow.validate()
    assert not [issue for issue in cleanup_report.issues if issue.code == "dead_output"]


def test_flow_stages_group_nodes_schedule_and_record_stage_on_spans() -> None:
    flow = Flow("staged")
    ticket = flow.input(Ticket)
    with flow.stage("classify", wake="turn") as classify:
        assert isinstance(classify, FlowStage)
        check = classify.node(_stage_check, inputs={"ticket": ticket}, name="check")
        assert classify.nodes == ("check",)
    with flow.stage("answer", reopen=True) as answer:
        reply = answer.node(_stage_reply, inputs={"check": check}, name="reply")
    flow.output(reply)

    stages = flow.stages
    assert [stage.name for stage in stages] == ["classify", "answer"]
    assert [group.name for group in stages[0].groups] == ["check"]
    assert [group.name for group in stages[1].groups] == ["reply"]
    assert stages[1].reopen is True
    schedule = flow.pipeline.turn_schedule
    assert isinstance(schedule, StagedSchedule)
    assert [stage.name for stage in schedule.stages] == ["classify", "answer"]

    store = TraceStore(":memory:")
    result = flow.run(Ticket(text="refund"), tracer=Tracer(store=store))
    reply_art = result.latest(Reply)
    assert reply_art is not None and reply_art.data.text == "covered=True"
    items = asyncio.run(store.query())["items"]
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    assert [(span.agent, span.stage) for span in trace.spans] == [
        ("check", "classify"),
        ("reply", "answer"),
    ]
    enters = [d for d in trace.decisions if d.code == "stage_enter"]
    assert [
        (
            d.detail["stage"],
            d.detail["order"],
            d.detail["wake"],
            d.detail["reopen"],
            d.detail["node_count"],
            d.detail["nodes"],
        )
        for d in enters
    ] == [
        ("classify", "1/2", "turn", "false", "1", "check"),
        ("answer", "2/2", "turn", "true", "1", "reply"),
    ]
    settles = [d for d in trace.decisions if d.code == "stage_settled"]
    assert [d.detail["stage"] for d in settles] == ["classify", "answer"]
    assert all("runs" in d.detail and float(d.detail["ms"]) >= 0 for d in settles)


def test_flow_stage_recipes_and_stage_validation_rules() -> None:
    from reactifact.recipes import add_window_pruner

    flow = Flow("stage-recipe")
    ticket = flow.input(Ticket)
    with flow.stage("work") as stage:
        add_window_pruner(stage, source=ticket, keep=1, name="prune")
        check = stage.node(_stage_check, inputs={"ticket": ticket}, name="check")
    flow.output(check)
    assert [group.name for group in flow.groups] == ["prune", "check"]
    assert flow.stages[0].groups[0].name == "prune"

    flat = Flow("flat")
    flat_ticket = flat.input(Ticket)
    flat.node(_stage_check, inputs={"ticket": flat_ticket}, name="check")
    with pytest.raises(ValueError, match="already has flat nodes"):
        flat.stage("late")

    staged = Flow("staged-errors")
    staged_ticket = staged.input(Ticket)
    with pytest.raises(ValueError, match="no nodes"), staged.stage("empty") as empty:
        pass
    assert isinstance(empty, FlowStage)
    with pytest.raises(RuntimeError, match="already closed"):
        empty.node(_stage_check, inputs={"ticket": staged_ticket}, name="after")

    with pytest.raises(ValueError, match="nested"), staged.stage("outer") as outer:
        outer.node(_stage_check, inputs={"ticket": staged_ticket}, name="ok")
        with staged.stage("inner"):
            pass
    with pytest.raises(ValueError, match="stage.node"), staged.stage("next"):
        staged.node(_stage_check, inputs={"ticket": staged_ticket}, name="bad")
    with pytest.raises(ValueError, match="more than once"):
        staged.stage("outer")
    with pytest.raises(ValueError, match="non-empty"):
        staged.stage("")


def test_native_flow_span_records_step_run_writes_and_llm_tool_attribution() -> None:
    flow = Flow("native-trace")
    ticket = flow.input(Ticket)
    reply = flow.node(
        _stage_llm_reply,
        inputs={"ticket": ticket},
        name="reply",
    )
    flow.output(reply)
    store = TraceStore(":memory:")
    result = flow.run(
        Ticket(text="hello"),
        resources=RuntimeResources(llm=FakeLLM("hi there")),
        tracer=Tracer(store=store),
    )
    assert result.latest(Reply) is not None
    items = asyncio.run(store.query())["items"]
    trace = asyncio.run(store.get(items[0]["id"]))
    assert trace is not None
    span = trace.spans[0]
    assert span.agent == "reply"
    assert span.produces and span.produces[0].name == "reply"
    assert span.produces[0].operations >= 1
    assert span.produces[0].latency_ms >= 0
    assert span.writes[0].data_type == "Reply"
    assert span.llm_calls[0].step == "reply"

    tool_flow = Flow("native-tool-trace")
    tool_ticket = tool_flow.input(Ticket)
    tool_reply = tool_flow.node(
        _stage_tool_reply,
        inputs={"ticket": tool_ticket},
        name="tool-reply",
    )
    tool_flow.output(tool_reply)
    tool_store = TraceStore(":memory:")
    tool_flow.run(
        Ticket(text="x"),
        tracer=Tracer(store=tool_store),
    )
    tool_items = asyncio.run(tool_store.query())["items"]
    tool_trace = asyncio.run(tool_store.get(tool_items[0]["id"]))
    assert tool_trace is not None
    tool_span = tool_trace.spans[0]
    assert tool_span.produces[0].name == "tool-reply"
    assert tool_span.tools[0].produce == "tool-reply"
