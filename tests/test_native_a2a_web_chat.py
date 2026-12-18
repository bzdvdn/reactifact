"""Native adapters: A2A client/server/remote node, typed HTTP pipeline/chat
routes, and the Chat facade/engine over Flow."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from reactifact import (
    Artifact,
    Chat,
    Consume,
    Context,
    Flow,
    PendingQuestion,
    RunConfig,
    RuntimeResources,
    SessionStore,
)
from reactifact.a2a import (
    A2AAgentTool,
    A2AClient,
    A2AError,
    A2ARemoteProduce,
    Message,
    Task,
    TaskStatus,
    create_a2a_router,
    remote_agent,
)
from reactifact.a2a.models import (
    JSONRPCRequest,
    MessageSendParams,
    UserMessage,
    artifact_from_text,
    reply_message,
)
from reactifact.a2a.remote import A2ARemoteStep
from reactifact.a2a.server import (
    _MAX_TASKS,
    _A2AServer,
    default_create_message,
    default_reply,
)
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.interrupt import QuestionKind
from reactifact.providers import LLMProvider, LLMRequest, LLMResponse
from reactifact.runtime import Runtime
from reactifact.web import (
    ChatRoutes,
    PipelineRoutes,
    create_chat_app,
    create_chat_router,
    create_http_app,
    create_pipeline_router,
)
from reactifact.web.common import (
    SSEEvent,
    _check_path,
    create_sse_response,
    error_payload,
    install_error_handlers,
    install_request_id,
    request_id_of,
    sse,
    sse_stream,
)


class Question(BaseModel):
    text: str


class Unproduced(BaseModel):
    text: str


class Answer(BaseModel):
    text: str
    sources: list[str] = []


async def _answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


async def _needs_unproduced(value: Unproduced) -> Answer:
    return Answer(text=value.text)


def _qa_flow() -> Flow:
    flow = Flow("qa")
    question = flow.input(Question)
    reply = flow.node(_answer, inputs={"question": question}, name="answer")
    flow.output(reply)
    return flow


async def _echo_user(msg: UserMessage) -> Answer:
    return Answer(text=msg.text.upper())


def _echo_flow() -> Flow:
    flow = Flow("echo")
    msg = flow.input(UserMessage)
    node = flow.node(_echo_user, inputs={"msg": msg}, name="echo")
    flow.output(node)
    return flow


class SlowAnswer(BaseModel):
    text: str = "slow"


async def _slow_user(msg: UserMessage) -> SlowAnswer:
    await asyncio.sleep(30)
    return SlowAnswer()


def _slow_group():
    flow = Flow("slow")
    msg = flow.input(UserMessage)
    node = flow.node(_slow_user, inputs={"msg": msg}, name="slow")
    flow.output(node)
    return flow.groups[0]


async def _ask_or_answer(
    art: Artifact[UserMessage | PendingQuestion],
) -> Answer | PendingQuestion:
    data = art.data
    if isinstance(data, PendingQuestion):
        if not data.answered:
            return None
        return Answer(text=f"resolved: {data.answer_text()}")
    return PendingQuestion(
        question="What value?",
        kind=QuestionKind.CLARIFY,
        notes={"agent": "asker"},
    )


def _hitl_group():
    flow = Flow("asker")
    msg = flow.input(UserMessage)
    resume = flow.watch(PendingQuestion).changed.where(lambda q: bool(q.answered))
    node = flow.node(
        _ask_or_answer,
        inputs={"art": flow.any_of(msg, resume)},
        name="asker",
    )
    flow.output(node)
    return flow.groups[0]


def _a2a_app(agents, **kwargs):
    app = FastAPI()
    app.include_router(create_a2a_router(agents, name="echo-app", **kwargs))
    return app


def _rpc(client: TestClient, method: str, params: dict) -> dict:
    response = client.post(
        "/",
        json=JSONRPCRequest(id="1", method=method, params=params).model_dump(
            mode="json"
        ),
    )
    assert response.status_code == 200
    return response.json()


def test_a2a_models_helpers_and_defaults():
    msg = Message.user("hello")
    assert msg.text == "hello" and msg.role == "user"
    assert Message.agent("hi").role == "agent"
    assert reply_message("x", task_id="t", context_id="c").taskId == "t"
    art = artifact_from_text("hi", artifact_id="a1")
    assert art.parts[0].as_text() == "hi"
    task = Task(
        id="t1",
        contextId="c1",
        status=TaskStatus(state="completed", message=Message.agent("done")),
    )
    assert Task.model_validate(task.model_dump(mode="json")).status.state == "completed"
    ctx = Context()
    sid = default_create_message(ctx, "hello")
    assert ctx.get(sid).data.text == "hello"
    assert default_reply(ctx, sid) == "hello"
    empty = Context()
    assert default_reply(empty, "") == ""


def test_a2a_server_card_rpc_tasks_stream_and_hitl():
    app = _a2a_app([_echo_flow().groups[0]])
    client = TestClient(app)
    for path in ("/.well-known/agent-card.json", "/.well-known/agent.json"):
        card = client.get(path).json()
        assert card["name"] == "echo-app"
        assert card["capabilities"]["streaming"] is True
        assert [skill["id"] for skill in card["skills"]] == ["echo"]

    body = _rpc(
        client,
        "message/send",
        {"message": Message.user("hi").model_dump(mode="json")},
    )
    task = body["result"]
    assert task["status"]["state"] == "completed"
    assert task["artifacts"][0]["parts"][0]["text"] == "HI"
    task_id = task["id"]
    fetched = _rpc(client, "tasks/get", {"id": task_id})
    assert fetched["result"]["id"] == task_id
    missing = _rpc(client, "tasks/get", {"id": "nope"})
    assert missing["error"]["code"] == -32001
    cancel = _rpc(client, "tasks/cancel", {"id": task_id})
    assert cancel["result"]["status"]["state"] == "completed"
    missing_cancel = _rpc(client, "tasks/cancel", {"id": "nope"})
    assert missing_cancel["error"]["code"] == -32001
    unknown = _rpc(client, "nope", {})
    assert unknown["error"]["code"] == -32601
    bad_post = client.post(
        "/", content="not json", headers={"content-type": "application/json"}
    )
    assert bad_post.status_code == 200 and bad_post.json()["error"]["code"] == -32700
    invalid_params = _rpc(client, "message/send", {"message": {"bad": 1}})
    assert invalid_params["error"]["code"] == -32602
    invalid_stream = _rpc(client, "message/stream", {"bad": 1})
    assert invalid_stream["error"]["code"] == -32602

    stream_resp = client.post(
        "/",
        json=JSONRPCRequest(
            id="s1",
            method="message/stream",
            params={"message": Message.user("streamed").model_dump(mode="json")},
        ).model_dump(mode="json"),
    )
    assert stream_resp.status_code == 200
    frames = [
        line for line in stream_resp.text.splitlines() if line.startswith("data:")
    ]
    assert len(frames) >= 2
    assert "task" in frames[-1]

    # HITL input-required then resume
    hitl_app = _a2a_app([_hitl_group()])
    hitl_client = TestClient(hitl_app)
    first = _rpc(
        hitl_client,
        "message/send",
        {"message": Message.user("please help").model_dump(mode="json")},
    )["result"]
    assert first["status"]["state"] == "input-required"
    resumed = _rpc(
        hitl_client,
        "message/send",
        {"message": Message.user("42", taskId=first["id"]).model_dump(mode="json")},
    )["result"]
    assert resumed["status"]["state"] == "completed"
    assert "resolved: 42" in resumed["artifacts"][0]["parts"][0]["text"]

    # cancel a pending task
    pending_app = _a2a_app([_hitl_group()])
    pclient = TestClient(pending_app)
    p_task = _rpc(
        pclient,
        "message/send",
        {"message": Message.user("wait").model_dump(mode="json")},
    )["result"]
    canceled = _rpc(pclient, "tasks/cancel", {"id": p_task["id"]})["result"]
    assert canceled["status"]["state"] == "canceled"


def test_a2a_server_store_bound_stream_cancel_and_errors():
    group = _echo_flow().groups[0]
    server = _A2AServer(
        [group],
        context_factory=Context,
        create_message=default_create_message,
        reply=default_reply,
        budget=None,
        max_iterations=100,
    )
    for _ in range(_MAX_TASKS + 20):
        server._record_for(Message.user("hi"))
    assert len(server._tasks) <= _MAX_TASKS
    assert server.get("missing") is None
    assert server.cancel("missing") is None

    slow_server = _A2AServer(
        [_slow_group()],
        context_factory=Context,
        create_message=default_create_message,
        reply=default_reply,
        budget=None,
        max_iterations=100,
    )
    params = MessageSendParams(message=Message.user("hi"))

    async def run_cancel():
        agen = slow_server.stream("1", params)
        assert (await agen.__anext__()).startswith("data:")
        puller = asyncio.create_task(agen.__anext__())
        await asyncio.sleep(0)
        puller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await puller
        await agen.aclose()
        for _ in range(10):
            await asyncio.sleep(0)
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(run_cancel()) == []


def test_a2a_client_protocol_tool_and_remote_node():
    fastapi_app = _a2a_app([_echo_flow().groups[0]])

    async def scenario():
        transport = httpx.ASGITransport(app=fastapi_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http_client:
            client = A2AClient(
                "http://test/",
                card_url="http://test/.well-known/agent-card.json",
                client=http_client,
                headers={"x-test": "1"},
            )
            card = await client.fetch_agent_card()
            assert card.name == "echo-app"
            task = await client.send("hello")
            assert isinstance(task, Task)
            assert task.status.state == "completed"
            msg = await client.send(Message.user("again"))
            assert isinstance(msg, Task)
            nonblocking = await client.send("nb", blocking=False)
            assert isinstance(nonblocking, Task)
            got = await client.get_task(task.id)
            assert got.id == task.id
            cancelled = await client.cancel_task(task.id)
            assert cancelled.id == task.id
            with pytest.raises(A2AError) as err:
                await client.get_task("missing")
            assert err.value.code == -32001
            streamed = [event async for event in client.stream("stream")]
            assert streamed
            await client.aclose()

            # direct API assumes external client lifecycle when injected? aclose closed http_client; use new client
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app), base_url="http://test"
        ) as tool_http:
            tool_client = A2AClient(
                "http://test/",
                card_url="http://test/.well-known/agent-card.json",
                client=tool_http,
            )
            agent_tool = A2AAgentTool(tool_client, name="remote_tool")
            empty = await agent_tool.execute({})
            assert empty.error
            ok = await agent_tool.execute({"message": "hey"})
            assert ok.ok and ok.text == "HEY"
            ok_msg = await A2AAgentTool(
                "http://test/",
                client=tool_http,
                card_url="http://test/.well-known/agent-card.json",
            ).execute({"message": "yo"})
            assert ok_msg.ok

            async def bad_send(text, **kwargs):
                raise A2AError(-1, "nope")

            bad_tool = A2AAgentTool("http://x/")
            bad_tool.client = SimpleNamespace(url="http://x/", send=bad_send)
            bad = await bad_tool.execute({"message": "x"})
            assert not bad.ok and "A2A error" in bad.error

            async def message_send(text, **kwargs):
                return Message.agent("direct")

            tool_msg = A2AAgentTool("http://x/")
            tool_msg.client = SimpleNamespace(url="http://x/", send=message_send)
            out = await tool_msg.execute({"message": "x"})
            assert out.text == "direct"

            async def dict_send(text, **kwargs):
                return {"kind": "other", "x": 1}

            tool_other = A2AAgentTool("http://x/")
            tool_other.client = SimpleNamespace(url="http://x/", send=dict_send)
            out_other = await tool_other.execute({"message": "x"})
            assert out_other.ok and out_other.text == ""

            # remote_agent runtime node
            node = remote_agent(
                "remote",
                tool_client,
                consumes=[Consume(Question)],
                output_type=Answer,
            )
            ctx = Context(resources=RuntimeResources())
            ctx.create(Question(text="hello"))
            await Runtime(ctx, groups=[node]).arun()
            assert ctx.latest(Answer).data.text == "HELLO"

            # on= alias
            alias_node = remote_agent(
                "remote2", tool_client, on=Question, output_type=Answer
            )
            assert alias_node.name == "remote2"
            assert A2ARemoteStep is A2ARemoteProduce
            produce = A2ARemoteProduce(tool_client, output_type=Answer, name="p")
            assert produce.artifact_type is Answer
            assert PendingQuestion in produce.produces
            assert await produce.compute(Context(), None) is None

    asyncio.run(scenario())


def test_remote_agent_input_required_and_resume():
    app = _a2a_app([_hitl_group()])

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            client = A2AClient(
                "http://test/",
                card_url="http://test/.well-known/agent-card.json",
                client=http,
            )
            node = remote_agent(
                "remote", client, consumes=[Consume(Question)], output_type=Answer
            )
            ctx = Context(resources=RuntimeResources())
            ctx.create(Question(text="help"))
            runtime = Runtime(ctx, groups=[node])
            await runtime.arun()
            questions = list(ctx.pending_questions())
            assert len(questions) == 1
            assert questions[0].data.notes["a2a_agent"] == "remote"
            ctx.resume(questions[0].id, "99")
            await runtime.arun()
            answer = ctx.latest(Answer)
            assert answer is not None and "resolved: 99" in answer.data.text

    asyncio.run(scenario())


class RecordingLLM(LLMProvider):
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text="{}")

    async def stream(self, request: LLMRequest):
        yield LLMResponse(text="")


def test_pipeline_http_routes_errors_stream_idempotency_and_options():
    flow = _qa_flow()
    app = flow.compile()
    http = create_http_app(app, traces=False, contracts=True)
    client = TestClient(http)
    assert client.get("/health").json() == {"ok": True}
    response = client.post(
        "/run", json={"text": "hello"}, headers={"X-Request-ID": "r1"}
    )
    assert response.status_code == 200
    assert response.json() == {"text": "HELLO", "sources": []}
    assert response.headers["X-Request-ID"] == "r1"
    assert client.post("/run", json={"bad": 1}).status_code == 422
    assert client.get("/contracts").status_code == 200
    assert client.get("/api/contracts").json()["agents"]
    assert client.get("/contracts.md").status_code == 200
    stream = client.post("/stream", json={"text": "hi"})
    assert stream.status_code == 200
    assert "event: progress" in stream.text and "event: done" in stream.text
    assert (
        client.post(
            "/stream", json={"text": "hi"}, headers={"Idempotency-Key": "k"}
        ).json()["error"]["code"]
        == "idempotency_not_configured"
    )
    assert (
        client.post(
            "/run", json={"text": "hi"}, headers={"Idempotency-Key": "k"}
        ).json()["error"]["code"]
        == "idempotency_not_configured"
    )

    # idempotency with SessionStore
    store = SessionStore(InMemoryKVBackend())
    http_idem = create_pipeline_router(
        app,
        invocations=store,
        with_health=False,
        routes_override=PipelineRoutes(run="/run", stream="/stream", health=None),
    )
    app_idem = FastAPI()
    app_idem.include_router(http_idem)
    iclient = TestClient(app_idem)
    first = iclient.post(
        "/run", json={"text": "x"}, headers={"Idempotency-Key": "idem1"}
    )
    assert first.status_code == 200
    replay = iclient.post(
        "/run", json={"text": "x"}, headers={"Idempotency-Key": "idem1"}
    )
    assert (
        replay.status_code == 200
        and replay.headers.get("Idempotent-Replayed") == "true"
    )
    reuse = iclient.post(
        "/run", json={"text": "other"}, headers={"Idempotency-Key": "idem1"}
    )
    assert reuse.status_code == 422
    stream_idem = iclient.post(
        "/stream", json={"text": "x"}, headers={"Idempotency-Key": "z"}
    )
    assert stream_idem.status_code == 400
    assert stream_idem.json()["error"]["code"] == "idempotency_not_supported"
    assert iclient.get("/health").status_code == 404

    # request_factory sync/async; custom routes
    async def factory(request):
        return {"tenant": request.headers.get("x-tenant", "")}

    custom = create_pipeline_router(
        app,
        prefix="/api",
        request_factory=factory,
        routes_override={"run": "/go", "stream": None, "health": "/ok"},
    )
    capp = FastAPI()
    capp.include_router(custom)
    cclient = TestClient(capp)
    assert cclient.get("/api/ok").json() == {"ok": True}
    assert cclient.post("/api/go", json={"text": "custom"}).status_code == 200
    with pytest.raises(ValueError, match="must start"):
        create_pipeline_router(app, routes_override={"run": "bad"})
    with pytest.raises((ValueError, AttributeError)):
        create_pipeline_router(object())

    # traces=True requires store, contracts failure
    with pytest.raises(ValueError, match="needs RunConfig"):
        create_http_app(app, traces=True)
    bad_flow = Flow("bad")
    q = bad_flow.input(Question)
    node = bad_flow.node(_answer, inputs={"question": q}, name="a")
    bad_flow.node(_needs_unproduced, name="dangling")
    bad_flow.output(node)
    bad_app = bad_flow.compile(validate=False)
    with pytest.raises(RuntimeError, match="contracts are invalid"):
        create_http_app(bad_app, validate=True)


def test_chat_facade_http_routes_events_and_history():
    flow = _qa_flow()
    app = flow.compile()
    chat = Chat(
        app,
        config=RunConfig(resources=RuntimeResources(llm=RecordingLLM())),
    )
    assert chat.validate().ok
    assert chat.describe().agents
    assert chat.effective_agents()
    assert chat.budget is None
    assert chat.turn_schedule is not None
    assert chat.store is not None
    payload = asyncio.run(chat.invoke("hello", session_id="s1"))
    assert payload["reply"] == "HELLO"
    assert payload["answer"]["text"] == "HELLO"
    assert asyncio.run(chat.answer("again", session_id="s2")).text == "AGAIN"
    assert asyncio.run(chat.session("s1")).context.list_artifacts(Answer)
    history = asyncio.run(chat.history("s1"))
    assert history["messages"]
    state = {"turns": []}

    @contextlib.asynccontextmanager
    async def per_turn(text, session_id, request):
        state["turns"].append((text, session_id))
        yield

    chat_pt = Chat(flow, per_turn=per_turn, validate=False)
    assert asyncio.run(chat_pt.invoke("pt", "s"))["reply"] == "PT"
    assert state["turns"] == [("pt", "s")]

    def seed_factory(text, session_id, request):
        return Question(text=f"{text}:{session_id}:{request.get('u', '')}")

    chat_seed = Chat(flow, seed_factory=seed_factory, validate=False)
    assert (
        asyncio.run(chat_seed.invoke("q", "s", request={"u": "bob"}))["reply"]
        == "Q:S:BOB"
    )

    # HTTP chat app
    routes = ChatRoutes(
        stream="/chat/stream",
        invoke="/chat",
        history="/chat/history",
        clear="/chat/clear",
        clear_method="POST",
        history_messages=True,
    )
    chat_http = create_chat_app(
        chat,
        routes=routes,
        traces=False,
        contracts=True,
        request_factory=lambda req: {"u": req.headers.get("x-user", "")},
    )
    client = TestClient(chat_http)
    assert client.get("/api/health").json() == {"ok": True}
    invoke = client.post("/api/chat", json={"message": "hey", "session_id": "h1"})
    assert invoke.status_code == 200 and invoke.json()["reply"] == "HEY"
    hist = client.get("/api/chat/history", params={"session_id": "h1"})
    assert hist.status_code == 200 and isinstance(hist.json(), list)
    clear = client.post("/api/chat/clear", params={"session_id": "h1"})
    assert clear.status_code == 200
    stream = client.post(
        "/api/chat/stream", json={"message": "stream", "session_id": "h2"}
    )
    assert stream.status_code == 200
    assert "event: session" in stream.text and "event: message" in stream.text
    assert client.get("/api/contracts").status_code == 200

    # default path routes and without health, custom event names/forward/done
    custom_router = create_chat_router(
        chat,
        prefix="/x",
        with_health=False,
        routes_override={
            "stream": "/s",
            "history": "/h",
            "clear": "/c",
            "invoke": None,
        },
        event_names={"message": "content"},
        forward_kinds=["message"],
        payload_shaper=lambda event: {"custom": event.kind.value},
        done_event="done",
        heartbeat=None,
    )
    capp = FastAPI()
    capp.include_router(custom_router)
    cclient = TestClient(capp)
    out = cclient.post("/x/s", json={"message": "hi", "session_id": "s9"})
    assert out.status_code == 200
    assert "event: content" in out.text and "event: done" in out.text
    assert client.get("/x/health").status_code == 404
    assert cclient.get("/x/h", params={"session_id": "s9"}).status_code == 200
    assert cclient.delete("/x/c", params={"session_id": "s9"}).status_code == 200
    with pytest.raises(ValueError, match="clear_method"):
        create_chat_router(chat, routes_override={"clear_method": "PATCH"})
    with pytest.raises(ValueError, match="must start"):
        create_chat_router(chat, routes_override={"stream": "bad"})
    with pytest.raises(ValueError, match="needs Chat"):
        create_chat_app(chat, traces=True)
    bad_flow = Flow("bad-chat")
    bq = bad_flow.input(Question)
    bn = bad_flow.node(_answer, inputs={"question": bq}, name="a")
    bad_flow.node(_needs_unproduced, name="dangling")
    bad_flow.output(bn)
    bad_chat = Chat(bad_flow, validate=False)
    with pytest.raises(RuntimeError, match="contracts are invalid"):
        create_chat_app(bad_chat, validate=True)

    # test_client overrides and lifespans
    with chat.test_client() as tclient:
        assert asyncio.run(tclient.invoke("z", "t"))["reply"] == "Z"
        assert asyncio.run(tclient.answer("z2", "t2")).text == "Z2"
        assert asyncio.run(tclient.history("t"))["messages"]
        events = asyncio.run(_collect_events(tclient.stream("s", "t3")))
        assert events
        tclient.override(LLMProvider, RecordingLLM())
    # parent app chat lifecycle
    app_flow = _qa_flow().compile()
    app_chat = app_flow.chat()
    asyncio.run(app_chat.invoke("hi"))

    async def enter_parent():
        async with app_chat as entered:
            return await entered.invoke("yo")

    assert asyncio.run(enter_parent())["reply"] == "YO"


async def _collect_events(agen):
    return [event async for event in agen]


def test_chat_hitl_resume_pending_and_errors():
    async def ask_or_answer(
        art: Artifact[Question | PendingQuestion],
    ) -> Answer | PendingQuestion:
        data = art.data
        if isinstance(data, PendingQuestion):
            if not data.answered:
                return None
            return Answer(text=f"resolved: {data.answer_text()}")
        return PendingQuestion(
            question="Deploy?",
            kind=QuestionKind.APPROVAL,
            notes={"agent": "asker"},
        )

    flow = Flow("hitl")
    q = flow.input(Question)
    pending = flow.watch(PendingQuestion).changed.where(lambda p: bool(p.answered))
    node = flow.node(
        ask_or_answer,
        inputs={"art": flow.any_of(q, pending)},
        name="asker",
    )
    flow.output(node.case(Answer))
    chat = Chat(flow, resume_pending=True, validate=False)
    waiting = asyncio.run(chat.invoke("ship", "s"))
    assert waiting.get("waiting") is True
    assert waiting["question"]["kind"] == "approval"
    resumed = asyncio.run(chat.invoke("yes", "s"))
    assert resumed["waiting"] is False
    assert resumed["reply"] == "resolved: yes"
    assert chat.reply_fallback()["waiting"] is False


def test_web_common_sse_error_payload_and_request_id():
    assert sse("x", {"a": 1}, id="1", retry=5).startswith("event: x\nid: 1\nretry: 5\n")
    req = type("Req", (), {"headers": {"X-Request-ID": "rid"}, "state": object()})()
    assert request_id_of(req) == "rid"

    class S:
        request_id = "state-rid"
        reactifact_run_id = "run-1"

    req2 = type("Req2", (), {"headers": {}, "state": S()})()
    assert request_id_of(req2) == "state-rid"
    payload = error_payload(ValueError("bad"), req2)
    assert payload["error"]["code"] == "value_error"
    assert payload["error"]["trace_id"] == "run-1"
    with pytest.raises(ValueError, match="must start"):
        _check_path("bad", "x")
    _check_path(None, "x")

    async def gens():
        yield SSEEvent("a", {"x": 1})

    async def collect(iterable):
        return [chunk async for chunk in iterable]

    chunks = asyncio.run(collect(sse_stream(gens(), heartbeat=None)))
    assert any("event: a" in c for c in chunks)
    chunks_ping = asyncio.run(collect(sse_stream(gens(), heartbeat=0.001)))
    assert any("event: a" in c for c in chunks_ping)

    # error stream and done frames
    async def failing():
        yield SSEEvent("a", {})
        raise RuntimeError("boom")

    from starlette.testclient import TestClient as StarletteClient

    app = FastAPI()
    from fastapi import FastAPI as _FA  # noqa: F401

    @app.get("/s")
    async def s_route():
        return create_sse_response(failing(), heartbeat=None, done_event="done")

    @app.get("/n")
    async def n_route():
        return create_sse_response(
            failing(), heartbeat=None, error_event=None, done_event=None
        )

    c = StarletteClient(app)
    assert "event: error" in c.get("/s").text and "event: done" in c.get("/s").text
    assert c.get("/n").status_code == 200

    # error handlers mapping
    from reactifact.authz import AuthorizationError

    eh_app = FastAPI()
    install_request_id(eh_app)
    install_error_handlers(eh_app)

    @eh_app.get("/fail")
    async def fail():
        raise AuthorizationError("run", "resource")

    fc = TestClient(eh_app)
    r = fc.get("/fail")
    assert r.status_code == 403 and r.json()["error"]["code"] == "authorization_error"
