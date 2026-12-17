"""The public typed Chat facade."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Application, Chat, Context, RunConfig, RuntimeResources
from reactifact._pipeline import Pipeline
from reactifact._step import step


class Question(BaseModel):
    text: str
    session_id: str = ""


class Answer(BaseModel):
    text: str
    sources: list[str] = []


class TaggedQuestion(BaseModel):
    text: str
    category: str = ""


@step(select=Question)
def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper(), sources=["doc.md"])


def _chat(steps, seed_type=Question, answer_type=Answer, *, resources=None, **kwargs):
    pipeline = Pipeline(seed_type=seed_type, answer_type=answer_type)
    pipeline.mount(steps)
    if resources is not None:
        config = kwargs.pop("config", None)
        kwargs["config"] = replace(config or RunConfig(), resources=resources)
    return Chat(pipeline=pipeline, **kwargs)


def test_chat_derives_seed_and_reply_from_types():
    chat = _chat([answer])
    reply = asyncio.run(chat.invoke("hello", session_id="s1"))
    assert reply["reply"] == "HELLO"
    assert reply["sources"] == ["doc.md"]
    assert reply["answer"]["text"] == "HELLO"


def test_chat_seed_factory_reads_request_and_per_turn_wraps_the_run():
    seen: list[tuple[str, str, str]] = []

    @step(select=TaggedQuestion)
    def tagged(question: TaggedQuestion) -> Answer:
        return Answer(text=f"{question.category}:{question.text}")

    @asynccontextmanager
    async def per_turn(text: str, session_id: str, request: dict[str, Any]):
        seen.append((text, session_id, request.get("category", "")))
        yield

    chat = _chat(
        [tagged],
        TaggedQuestion,
        Answer,
        seed_factory=lambda text, sid, req: TaggedQuestion(
            text=text, category=req.get("category", "")
        ),
        per_turn=per_turn,
    )
    reply = asyncio.run(chat.invoke("x", session_id="s2", request={"category": "k8s"}))
    assert reply["reply"] == "k8s:x"
    assert seen == [("x", "s2", "k8s")]


def test_chat_history_delegates_to_the_assistant():
    chat = _chat([answer])
    asyncio.run(chat.invoke("hi", session_id="s3"))
    history = asyncio.run(chat.history("s3"))
    assert history["messages"]


def test_chat_test_client_isolates_sessions_and_traces(tmp_path):
    chat = _chat([answer], store=str(tmp_path / "prod"))
    with chat.test_client() as client:
        reply = asyncio.run(client.invoke("hi", session_id="s1"))
        assert reply["reply"] == "HI"
        assert asyncio.run(client.history("s1"))["messages"]
        assert asyncio.run(chat.history("s1"))["messages"] == []
        assert client.traces is not None
        assert asyncio.run(client.traces.query(limit=10))["items"]


def test_chat_router_builds_a_fastapi_router():
    chat = _chat([answer])
    router = chat.router(prefix="/chat")

    paths = {route.path for route in router.routes}
    assert "/chat/chat/stream" in paths
    assert "/chat/runs/{session_id}" in paths
    assert "/chat/health" in paths


class Svc:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix


@step(select=Question)
def via_service(question: Question, svc: Svc) -> Answer:
    return Answer(text=f"{svc.prefix}:{question.text}")


def test_chat_accepts_run_config_and_explicit_values_win():
    config = RunConfig(
        resources=RuntimeResources().with_overrides({Svc: Svc("config")}),
        max_concurrency=3,
        isolate_errors=True,
    )
    chat = _chat([via_service], config=config)
    assert chat.config is config
    assert chat._engine._isolate_errors is True
    assert chat._engine._max_concurrency == 3
    assert asyncio.run(chat.answer("q")).text == "config:q"

    explicit = _chat(
        [via_service],
        config=config,
        resources=RuntimeResources().with_overrides({Svc: Svc("explicit")}),
    )
    assert asyncio.run(explicit.answer("q")).text == "explicit:q"


def test_chat_exposes_a_read_only_session_view():
    chat = _chat([answer])
    asyncio.run(chat.invoke("hello", session_id="inspect"))

    session = asyncio.run(chat.session("inspect"))

    assert session.session_id == "inspect"
    assert session.context.latest(Answer) is not None
    assert not hasattr(session, "save")


def test_chat_answer_returns_the_typed_model():
    chat = _chat([answer])
    result = asyncio.run(chat.answer("hello", session_id="typed"))
    assert isinstance(result, Answer)
    assert result.text == "HELLO"


def test_chat_answer_falls_back_to_the_session_for_a_custom_reply():
    chat = _chat(
        [answer],
        reply=lambda ctx, msg_id: {"reply": "custom", "waiting": False},
    )
    result = asyncio.run(chat.answer("hello", session_id="custom-reply"))
    assert isinstance(result, Answer)
    assert result.text == "HELLO"


def test_chat_traces_shortcut_records_runs():
    chat = _chat([answer], config=RunConfig(traces=True))
    try:
        asyncio.run(chat.invoke("hello", session_id="traced"))
        assert chat.trace_store is not None
        assert asyncio.run(chat.trace_store.query(limit=10))["items"]
    finally:
        chat.close()


def test_app_lifespan_owns_chat_resources_without_async_with_chat():
    @asynccontextmanager
    async def lifespan():
        resources = RuntimeResources()
        resources.register(Svc, Svc("app"))
        yield resources

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount([via_service])
    app = Application(pipeline, config=RunConfig(lifespan=lifespan))
    chat = app.chat()

    with pytest.raises(RuntimeError, match="Application with a lifespan"):
        asyncio.run(chat.invoke("outside", session_id="no-app"))

    async def run():
        async with app:
            return await chat.answer("inside", session_id="with-app")

    assert asyncio.run(run()).text == "app:inside"


def test_chat_lifespan_supplies_resources_once():
    @asynccontextmanager
    async def lifespan():
        resources = RuntimeResources()
        resources.register(Svc, Svc("live"))
        yield resources

    chat = _chat([via_service], config=RunConfig(lifespan=lifespan))
    with pytest.raises(RuntimeError, match="lifespan"):
        asyncio.run(chat.invoke("outside", session_id="no-enter"))

    async def run():
        async with chat:
            return await chat.answer("inside", session_id="entered")

    assert asyncio.run(run()).text == "live:inside"


def test_test_chat_overrides_a_typed_resource():
    chat = _chat([via_service], resources=RuntimeResources())
    with chat.test_client() as client:
        client.override(Svc, Svc("fake"))
        assert asyncio.run(client.answer("x", session_id="override")).text == "fake:x"


class TurnAnswer(BaseModel):
    query_id: str
    text: str


@step(select=Question, produces=TurnAnswer)
def turn_answer(question: Question, call) -> TurnAnswer:
    return TurnAnswer(query_id=call.trigger.id, text=question.text.upper())


def test_chat_accepts_a_declarative_chat_reply():
    from reactifact.chat import ChatReply

    reply = ChatReply(
        TurnAnswer,
        render=lambda data: data.text.lower(),
        extra=lambda artifact: {"answer_id": artifact.id},
    )
    chat = _chat([turn_answer], Question, TurnAnswer, reply=reply)
    payload = asyncio.run(chat.invoke("hello", session_id="s-reply"))
    assert payload["reply"] == "hello"
    assert payload["answer_id"]


def test_chat_turns_a_guardrail_violation_into_a_refusal():
    from reactifact.guardrails import GuardrailDecision, GuardrailPolicy

    class Block:
        name = "block"

        def check(self, data: object, context: object) -> GuardrailDecision:
            return GuardrailDecision(action="block", reason="not allowed")

    policy = GuardrailPolicy(guardrails=[Block()], on_violation="block")
    chat = _chat([answer], resources=RuntimeResources(guardrails=policy))

    payload = asyncio.run(chat.invoke("hello", session_id="guard"))

    assert payload["waiting"] is False
    assert "Request refused by a guardrail" in payload["reply"]


def test_chat_turns_an_authorization_error_into_a_refusal():
    from reactifact.authz import PermissionPolicy, Principal

    resources = RuntimeResources(
        principal=Principal(id="denied", capabilities=()),
        authorizer=PermissionPolicy(grants={}),
    )
    chat = _chat([answer], resources=resources)

    payload = asyncio.run(chat.invoke("hello", session_id="authz"))

    assert payload["waiting"] is False
    assert "Request refused" in payload["reply"]
    assert "may not run" in payload["reply"]


def test_app_owned_service_can_be_captured_by_per_turn_factory():
    class Shared:
        def __init__(self) -> None:
            self.prefix = "shared"
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    shared = Shared()

    def resources(_ctx):
        return RuntimeResources().with_overrides({Svc: Svc(shared.prefix)})

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount([via_service])
    app = Application(pipeline, config=RunConfig(resources=resources))
    chat = app.chat()

    async def run():
        try:
            return await chat.answer("q")
        finally:
            await shared.aclose()

    assert asyncio.run(run()).text == "shared:q"
    assert shared.closed is True


def test_chat_status_filter_can_select_progress_by_data():
    @step(select=Question)
    def noisy(question: Question, context: Context) -> Answer:
        context.announce("other", kind="agent", agent="other")
        context.announce("target", kind="agent", agent="service")
        context.announce("domain", kind="status")
        return Answer(text=question.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Answer)
    pipeline.mount([noisy])
    chat = Chat(
        pipeline=pipeline,
        status_kinds=("agent",),
        status_filter=lambda event: event.data.get("agent") == "service",
    )

    async def collect():
        return [event async for event in chat.stream("hi", session_id="filtered")]

    events = asyncio.run(collect())
    assert [event.message for event in events if event.kind == "status"] == ["target"]
