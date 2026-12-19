"""Chat lifecycle, resource ownership, memory agents and invocation records."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import (
    Chat,
    Flow,
    Invocation,
    RunConfig,
    RuntimeResources,
    SessionStore,
)
from reactifact.chat import ChatMemory
from reactifact.chat.errors import ChatConfigError
from reactifact.chat.hooks import _invocation_storage_key
from reactifact.checkpoints import InMemoryKVBackend
from reactifact.tracing import TraceStore


class Ask(BaseModel):
    text: str


class Ans(BaseModel):
    text: str


def _flow() -> Flow:
    async def answer(ask: Ask) -> Ans:
        return Ans(text=ask.text.upper())

    flow = Flow("chat-lifecycle")
    question = flow.input(Ask)
    reply = flow.node(answer, inputs={"ask": question}, name="answer")
    flow.output(reply)
    return flow


def _counted_flow(calls: list[int]) -> Flow:
    async def answer(ask: Ask) -> Ans:
        calls.append(1)
        return Ans(text=ask.text.upper())

    flow = Flow("chat-counted")
    question = flow.input(Ask)
    reply = flow.node(answer, inputs={"ask": question}, name="answer")
    flow.output(reply)
    return flow


def test_chat_trace_store_ownership_and_adapters(tmp_path: Path) -> None:
    flow = _flow()
    borrowed = TraceStore(":memory:")
    chat = Chat(flow, trace_store=borrowed, validate=False)
    assert chat.trace_store is borrowed
    chat.close()  # borrowed store stays open
    assert asyncio.run(borrowed.query())["items"] == []
    borrowed.close()

    owned = Chat(flow, config=RunConfig(traces=True), validate=False)
    assert owned.trace_store is not None and owned.trace_store is not borrowed
    owned.close()

    from_path = Chat(
        flow,
        config=RunConfig(traces=str(tmp_path / "traces.sqlite3")),
        validate=False,
    )
    assert isinstance(from_path.trace_store, TraceStore)
    from_path.close()

    app = flow.compile(config=RunConfig(traces=True), validate=False)
    inherited = Chat(app, validate=False)
    assert inherited.trace_store is app.trace_store
    inherited.close()  # app owns the store; close must not break it

    assert chat.router(prefix="/c") is not None
    http_app = chat.http(traces=False, contracts=False)
    assert http_app is not None


def test_chat_lifespan_enter_exit_and_guard() -> None:
    events: list[str] = []

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[RuntimeResources]:
        events.append("enter")
        resources = RuntimeResources()
        try:
            yield resources
        finally:
            events.append("exit")

    chat = Chat(_flow(), config=RunConfig(lifespan=lifespan), validate=False)
    with pytest.raises(RuntimeError, match="lifespan"):
        asyncio.run(chat.invoke("hi"))

    async def scenario() -> dict[str, Any]:
        async with chat as entered:
            assert entered is chat
            return await entered.invoke("hello", "s1")

    payload = asyncio.run(scenario())
    assert payload["reply"] == "HELLO"
    assert events == ["enter", "exit"]

    # Plain async-with without lifespan calls aclose/close.
    plain = Chat(_flow(), validate=False)
    asyncio.run(plain.__aenter__())
    asyncio.run(plain.__aexit__(None, None, None))


def test_chat_answer_paths_and_errors() -> None:
    flow = _flow()
    chat = Chat(flow, reply=lambda ctx, msg_id: {"reply": "custom"}, validate=False)
    result = asyncio.run(chat.answer("hello", "s1"))
    assert isinstance(result, Ans)
    assert result.text == "HELLO"

    no_answer = Chat(flow, validate=False)
    no_answer.answer_type = None
    with pytest.raises(TypeError, match="requires answer_type"):
        asyncio.run(no_answer.answer("hi"))

    broken = SessionStore(InMemoryKVBackend())

    async def fail_open(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("store down")

    broken.open = fail_open  # type: ignore[method-assign]
    chat_broken = Chat(flow, store=broken, validate=False)
    assert asyncio.run(chat_broken.history("s")) == {"messages": []}


def test_chat_invocation_replay_failed_retry_and_conflict() -> None:
    calls: list[int] = []
    chat = Chat(_counted_flow(calls), validate=False)

    first = asyncio.run(
        chat.invoke("hello", "s1", invocation=Invocation.new(idempotency_key="turn-1"))
    )
    assert first["reply"] == "HELLO" and len(calls) == 1
    replay = asyncio.run(
        chat.invoke("hello", "s1", invocation=Invocation.new(idempotency_key="turn-1"))
    )
    assert replay["reply"] == "HELLO" and len(calls) == 1

    attempts: list[int] = []

    async def flaky(ask: Ask) -> Ans:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("first attempt fails")
        return Ans(text=f"ok:{ask.text}")

    flaky_flow = Flow("flaky-chat")
    question = flaky_flow.input(Ask)
    reply = flaky_flow.node(flaky, inputs={"ask": question}, name="answer")
    flaky_flow.output(reply)
    flaky_chat = Chat(flaky_flow, fallback_reply="fallback", validate=False)
    failed = asyncio.run(
        flaky_chat.invoke(
            "x", "s2", invocation=Invocation.new(idempotency_key="turn-2")
        )
    )
    assert failed["error"] is True and len(attempts) == 1
    retried = asyncio.run(
        flaky_chat.invoke(
            "x", "s2", invocation=Invocation.new(idempotency_key="turn-2")
        )
    )
    assert retried["reply"] == "ok:x" and len(attempts) >= 2

    # A completed record without a message_id is treated as no replay payload
    # and replaced by a fresh execution.
    async def missing_message() -> None:
        await chat.store.put_invocation(
            _invocation_storage_key("s3", "turn-3"),
            {"status": "done", "claim_id": "old"},
        )

    asyncio.run(missing_message())
    before_calls = len(calls)
    fresh = asyncio.run(
        chat.invoke("again", "s3", invocation=Invocation.new(idempotency_key="turn-3"))
    )
    assert fresh["reply"] == "AGAIN" and len(calls) == before_calls + 1

    # An active running claim is a conflict, not a parallel execution.
    async def running_claim() -> None:
        await chat.store.put_invocation(
            _invocation_storage_key("s4", "turn-4"),
            {
                "status": "running",
                "claim_id": "active",
                "started_at": time.time(),
            },
        )

    asyncio.run(running_claim())
    with pytest.raises(ChatConfigError, match="already running"):
        asyncio.run(
            chat.invoke("x", "s4", invocation=Invocation.new(idempotency_key="turn-4"))
        )


def test_chat_open_failure_closes_per_turn_resources() -> None:
    class BrokenStore(SessionStore):
        async def open(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("open exploded")

    class TrackingResources(RuntimeResources):
        def __init__(self) -> None:
            super().__init__()
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    resources = TrackingResources()
    flow = _flow()
    app = flow.compile(validate=False)

    chat = Chat(
        app,
        store=BrokenStore(InMemoryKVBackend()),
        config=RunConfig(resources=lambda: resources),
        validate=False,
    )
    result = asyncio.run(chat.invoke("hi", "s"))
    assert result["error"] is True and resources.closed is True


def test_chat_memory_agents_keep_summarize_and_compact() -> None:
    class Msg(BaseModel):
        role: str
        text: str

    class Summary(BaseModel):
        text: str

    async def summarize(
        resources: RuntimeResources, previous: str, stale: list[Any]
    ) -> str | None:
        del resources, previous, stale
        return "digest"

    chat_keep = Chat(
        _flow(),
        memory=ChatMemory(message_type=Msg, keep=2),
        validate=False,
    )
    assert chat_keep.memory_agents
    assert chat_keep.memory is not None

    chat_summary = Chat(
        _flow(),
        memory=ChatMemory(message_type=Msg, summarize=summarize, summary_type=Summary),
        validate=False,
    )
    assert chat_summary.memory_agents

    chat_compact = Chat(
        _flow(),
        memory=ChatMemory(compact_commits=2),
        validate=False,
    )
    assert chat_compact.memory_agents == []
    assert chat_compact.effective_agents()


def test_chat_engine_requires_agents_and_propagates_memory_config() -> None:
    from reactifact.chat.engine import _ChatEngine

    with pytest.raises(TypeError, match="requires agents"):
        _ChatEngine(
            agents=None,  # type: ignore[arg-type]
            store=SessionStore(InMemoryKVBackend()),
            user_message=Ask,
            reply=lambda ctx, msg: {},
        )

    class Msg(BaseModel):
        role: str
        text: str

    # A malformed engine memory object (bypassing ChatMemory validation) is
    # still caught by the engine before running.
    broken = ChatMemory(compact_commits=1)
    engine = _ChatEngine(
        agents=_flow().groups,
        store=SessionStore(InMemoryKVBackend()),
        user_message=Ask,
        reply=lambda ctx, msg: {},
        memory=broken,
    )
    assert engine.memory_agents() == []
    from reactifact.chat.memory import ChatMemory as Memory

    object.__setattr__(broken, "message_types", ())
    object.__setattr__(broken, "message_type", None)
    object.__setattr__(broken, "keep", 2)
    # Force the engine-side guard even though ChatMemory validates normally.
    broken2 = Memory(compact_commits=1)
    object.__setattr__(broken2, "keep", 2)
    object.__setattr__(broken2, "message_type", None)
    object.__setattr__(broken2, "message_types", None)
    engine._memory = broken2
    with pytest.raises(ValueError, match="keep needs message_type"):
        engine.memory_agents()


def test_chat_does_not_save_twice_when_runtime_already_persisted() -> None:
    store = SessionStore(InMemoryKVBackend())
    calls: list[tuple[str, int]] = []
    original = store.save_session

    async def counted_save(session_id: str, context: Any) -> None:
        calls.append((session_id, context.version))
        await original(session_id, context)

    store.save_session = counted_save  # type: ignore[method-assign]
    chat = Chat(_flow(), store=store, validate=False, session_save_policy="per_turn")
    payload = asyncio.run(chat.invoke("hi", "s1"))
    assert payload["reply"] == "HI"
    # Runtime saved once at the end of the turn; the chat finally must not
    # append a second identical checkpoint.
    assert len(calls) == 1
    assert calls[0][0] == "s1"

    reloaded = asyncio.run(store.load_session("s1"))
    assert reloaded is not None and reloaded.latest(Ans).data.text == "HI"


def test_chat_trace_background_option_is_wired_and_flushed() -> None:
    flow = _flow()
    app = flow.compile(
        config=RunConfig(traces=True, trace_background=True), validate=False
    )
    assert app.tracer is not None and app.tracer.background is True

    async def scenario() -> None:
        await app.arun(Ask(text="x"))
        await app.tracer.flush()
        traces = await app.trace_store.query()
        assert traces["total"] == 1
        await app.aclose()  # idempotent flush + closes the owned store

    asyncio.run(scenario())
