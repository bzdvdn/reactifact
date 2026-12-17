"""Ask/Act/Progress keep data writes and UI signals typed."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable

from pydantic import BaseModel
from reactifact import (
    Application,
    Context,
    FakeLLM,
    LLMProvider,
    PendingQuestion,
    Progress,
    RuntimeResources,
)
from reactifact._pipeline import Pipeline
from reactifact._step import Step, step
from reactifact.interaction import Act, Ask
from reactifact.runtime import Runtime
from reactifact.streaming import ProgressEvent


class Ticket(BaseModel):
    id: str
    text: str


class Approval(BaseModel):
    approved: bool


class Answer(BaseModel):
    text: str


@step(select=Ticket)
def approve(ticket: Ticket) -> Ask:
    return Ask("Approve?", schema=Approval, id=f"approve:{ticket.id}")


@step(select=Ticket)
def notify(ticket: Ticket) -> Act:
    return Act("notify", key=f"notify:{ticket.id}", payload={"id": ticket.id})


@step(select=Ticket, produces=PendingQuestion)
async def approve_call(call) -> None:
    Ask("Approve?", schema=Approval, id=f"call:{call.trigger.id}").apply(call.effects)


@step(produces=Answer, select=Ticket)
def answer(ticket: Ticket, progress: Progress) -> Answer:
    progress("Считаю…", source="test")
    progress("Нашёл 2", count=2)
    return Answer(text=ticket.text)


@step(produces=Answer, select=Ticket)
async def answer_call(call) -> Answer:
    call.progress("call progress", tool="lookup")
    return Answer(text=call.trigger.data.text)


def test_ask_creates_a_pending_question():
    pipeline = Pipeline()
    pipeline.mount([approve])
    result = Application(pipeline, validate=False).run(Ticket(id="42", text="refund"))
    questions = result.context.pending_questions()
    assert len(questions) == 1
    assert questions[0].data.resolution_schema


def test_act_records_a_pending_action():
    pipeline = Pipeline()
    pipeline.mount([notify])
    result = Application(pipeline, validate=False).run(Ticket(id="7", text="x"))
    actions = result.context.pending_actions()
    assert len(actions) == 1
    assert actions[0].data.idempotency_key == "notify:7"


def test_stepcall_applies_ask():
    pipeline = Pipeline()
    pipeline.mount([approve_call])
    result = Application(pipeline, validate=False).run(Ticket(id="9", text="x"))
    assert len(result.context.pending_questions()) == 1


def _statuses(events: Iterable[ProgressEvent]) -> list[ProgressEvent]:
    return [event for event in events if event.kind == "status"]


def test_progress_publishes_announcements_with_payload() -> None:
    pipeline = Pipeline()
    pipeline.mount([answer])
    runner = Application(pipeline, validate=False)
    events = asyncio.run(_collect(runner.astream(Ticket(id="1", text="x"))))

    statuses = _statuses(events)
    assert [event.message for event in statuses] == ["Считаю…", "Нашёл 2"]
    assert statuses[0].data == {"source": "test"}
    assert statuses[1].data == {"count": 2}


def test_stepcall_exposes_progress() -> None:
    pipeline = Pipeline()
    pipeline.mount([answer_call])
    runner = Application(pipeline, validate=False)
    events = asyncio.run(_collect(runner.astream(Ticket(id="2", text="x"))))

    statuses = _statuses(events)
    assert [event.message for event in statuses] == ["call progress"]
    assert statuses[0].data == {"tool": "lookup"}


async def _collect(events: AsyncIterator[ProgressEvent]) -> list[ProgressEvent]:
    return [event async for event in events]


class UsesLLM(Step):
    select = (Ticket,)
    produces = (Answer,)

    async def run(self, ticket: Ticket, llm: LLMProvider | None) -> Answer:
        assert llm is not None
        return Answer(text="ok")


def test_optional_service_injection_resolves_a_provider() -> None:
    context = Context(resources=RuntimeResources(llm=FakeLLM("{}")))
    context.create(Ticket(id="3", text="x"))

    asyncio.run(Runtime(context, steps=[UsesLLM()]).arun())

    assert context.list_artifacts(Answer)[0].data.text == "ok"


class Prefs(BaseModel):
    out_dir: str = "/tmp"


class UsesPrefs(Step):
    select = (Ticket,)
    produces = (Answer,)

    async def run(self, ticket: Ticket, prefs: Prefs) -> Answer:
        return Answer(text=prefs.out_dir)


class UsesOptionalPrefs(Step):
    select = (Ticket,)
    produces = (Answer,)

    async def run(self, ticket: Ticket, prefs: Prefs | None) -> Answer:
        assert prefs is not None
        return Answer(text=prefs.out_dir)


class ConsumesPrefsArtifact(Step):
    select = (Prefs,)
    produces = (Answer,)

    async def run(self, prefs: Prefs) -> Answer:
        return Answer(text=prefs.out_dir)


def test_registered_pydantic_model_is_injected() -> None:
    resources = RuntimeResources()
    resources.register(Prefs, Prefs(out_dir="/resource"))
    context = Context(resources=resources)
    context.create(Ticket(id="4", text="x"))

    asyncio.run(Runtime(context, steps=[UsesPrefs()]).arun())

    assert context.list_artifacts(Answer)[0].data.text == "/resource"


def test_registered_pydantic_model_is_injected_when_optional() -> None:
    resources = RuntimeResources()
    resources.register(Prefs, Prefs(out_dir="/optional"))
    context = Context(resources=resources)
    context.create(Ticket(id="5", text="x"))

    asyncio.run(Runtime(context, steps=[UsesOptionalPrefs()]).arun())

    assert context.list_artifacts(Answer)[0].data.text == "/optional"


def test_unregistered_pydantic_model_still_resolves_as_artifact() -> None:
    context = Context()
    context.create(Prefs(out_dir="/artifact"))

    asyncio.run(Runtime(context, steps=[ConsumesPrefsArtifact()]).arun())

    assert context.list_artifacts(Answer)[0].data.text == "/artifact"


def test_registered_pydantic_model_wins_over_an_artifact() -> None:
    resources = RuntimeResources()
    resources.register(Prefs, Prefs(out_dir="/resource"))
    context = Context(resources=resources)
    context.create(Prefs(out_dir="/artifact"))

    asyncio.run(Runtime(context, steps=[ConsumesPrefsArtifact()]).arun())

    assert context.list_artifacts(Answer)[0].data.text == "/resource"


def test_question_kind_constants_name_framework_values():
    from reactifact.interrupt import QuestionKind
    from reactifact.recipes.approval import APPROVAL_KINDS

    assert QuestionKind.GENERAL == "general"
    assert QuestionKind.APPROVAL == "approval"
    assert QuestionKind.APPROVE == "approve"
    assert QuestionKind.CLARIFY == "clarify"
    assert {QuestionKind.APPROVAL, QuestionKind.APPROVE} == APPROVAL_KINDS
    assert QuestionKind.APPROVAL in APPROVAL_KINDS
    assert "approve" in APPROVAL_KINDS
    assert Ask("Deploy?").kind == QuestionKind.GENERAL
