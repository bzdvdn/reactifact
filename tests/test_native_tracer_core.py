"""Native tracing core: Tracer, CompositeTracer, RecordingLLM, RunTracer."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import Context, Invocation, RuntimeResources
from reactifact.commit import Commit, CommitRead, Write
from reactifact.decisions import Decision
from reactifact.events import Event, EventType
from reactifact.patches import Create, Link, Patch, Unlink, Update
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
    ToolCallDelta,
)
from reactifact.redaction import RegexRedactor
from reactifact.tools import ToolRun
from reactifact.tracing import OperationKind
from reactifact.tracing.models import AgentSpan, OperationRun, RunTrace, TraceLimits
from reactifact.tracing.tracer import (
    CompositeTracer,
    OperationScope,
    RecordingLLM,
    RunTracer,
    Tracer,
    _available_tool_names,
    _clip,
    _clip_messages,
    _message_fields,
    _parse_mode,
    _raw_tool_calls,
    _redact,
    current_agent_name,
    reset_current_agent,
    set_current_agent,
)


class Payload(BaseModel):
    text: str = ""


class GoodProvider(LLMProvider):
    model = "good-model"

    def __init__(
        self,
        *,
        fail: bool = False,
        stream_chunks: list[LLMResponseChunk] | None = None,
        stream_fail: bool = False,
        cancel: bool = False,
    ) -> None:
        self.fail = fail
        self.stream_chunks = stream_chunks or [
            LLMResponseChunk(text="hello "),
            LLMResponseChunk(
                text="world", usage={"prompt_tokens": 2, "completion_tokens": 3}
            ),
        ]
        self.stream_fail = stream_fail
        self.cancel = cancel

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if self.fail:
            raise ValueError("provider boom")
        return LLMResponse(
            text="ok response",
            raw={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"id": "1", "function": {"name": "lookup"}},
                                "skip-me",
                            ]
                        }
                    }
                ]
            },
            usage={"prompt": 4, "completion": 5},
        )

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")
        for chunk in self.stream_chunks:
            yield chunk
        if self.stream_fail:
            raise RuntimeError("stream boom")
        if self.cancel:
            raise asyncio.CancelledError()


class BadTracer(Tracer):
    wants_llm_deltas = True

    def on_turn_begin(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("turn begin")

    def on_generation_start(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("gen")

    def on_llm_delta(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("delta")

    def on_agent_start(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("agent")

    def on_agent_retry(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("retry")

    def on_tool_start(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("tool start")

    def on_tool_end(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("tool end")

    def on_commit(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("commit")

    def on_span(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("span")

    async def on_turn_end(self, trace: RunTrace) -> None:
        raise RuntimeError("turn end")


class RecordingTracer(Tracer):
    wants_llm_deltas = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.events: list[tuple[str, Any]] = []
        self.deltas: list[tuple[Any, ...]] = []
        self.trace: RunTrace | None = None

    def on_turn_begin(
        self, run_id: str, *, session_id: str, started_at: datetime
    ) -> None:
        self.events.append(("turn_begin", (run_id, session_id, started_at)))

    def on_generation_start(self, run_id: str, generation: int) -> None:
        self.events.append(("generation_start", generation))

    def on_llm_delta(self, *args: Any) -> None:
        self.deltas.append(args)

    def on_agent_start(self, agent: Any, event: Event, reads: list[CommitRead]) -> None:
        self.events.append(("agent_start", agent))

    def on_agent_retry(self, agent: Any, attempt: int, error: BaseException) -> None:
        self.events.append(("agent_retry", attempt))

    def on_tool_start(self, tool: str, args: dict[str, Any] | None) -> None:
        self.events.append(("tool_start", tool))

    def on_tool_end(self, run: ToolRun) -> None:
        self.events.append(("tool_end", run.tool))

    def on_commit(self, commit: Commit) -> None:
        self.events.append(("commit", commit.author))

    def on_span(self, span: AgentSpan) -> None:
        self.events.append(("span", span.agent))

    async def on_turn_end(self, trace: RunTrace) -> None:
        self.trace = trace
        self.events.append(("turn_end", trace.id))


def test_tracers_helpers_and_recording_llm_complete_stream() -> None:
    assert _clip("abcdef", 3) == "abc…"
    assert _clip("abc", None) == "abc"
    assert _redact("mail a@b.com", RegexRedactor()) == "mail [REDACTED:email]"
    assert _redact("x", None) == "x"

    class BadRedactor:
        def redact(self, text: str) -> str:
            raise RuntimeError("no redact")

    assert _redact("keep", BadRedactor()) == "keep"

    request = LLMRequest(
        messages=[
            Message.user("hi a@b.com"),
            {"role": "assistant", "content": "yo"},
            SimpleNamespace(role="tool", content="done"),
        ],
        temperature=0.3,
        max_tokens=50,
        response_format={"type": "json_object"},
        prompt_hash="hash",
        extra={
            "tools": [
                {"function": {"name": "lookup"}},
                {"name": "direct"},
                {"function": {}},
                "bad",
            ]
        },
    )
    assert _available_tool_names(request) == ["lookup", "direct"]
    assert _available_tool_names(LLMRequest(messages=[])) == []
    assert _message_fields(Message.user("x")) == ("user", "x")
    msgs = _clip_messages(request.messages, RegexRedactor())
    assert msgs[0]["content"] == "hi [REDACTED:email]"

    response = LLMResponse(
        text="body a@b.com",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {"id": "1", "function": {"name": "lookup"}},
                            3,
                        ]
                    }
                }
            ]
        },
        usage={"prompt": 4, "completion": 5},
    )
    calls = _raw_tool_calls(response)
    assert _parse_mode(response, calls) == "native"
    textual = LLMResponse(text='<tool_call>{"name": "x"}</tool_call>')
    assert _parse_mode(textual, []) == "textual"
    assert _parse_mode(None, []) == ""
    assert _raw_tool_calls(None) == []
    assert _raw_tool_calls(LLMResponse(text="", raw={"choices": []})) == []
    assert (
        _raw_tool_calls(LLMResponse(text="", raw={"choices": [{"message": {}}]})) == []
    )

    recorded: list[Any] = []
    deltas: list[tuple[str, str, str, bool]] = []
    inner = GoodProvider()
    llm = RecordingLLM(
        inner,
        on_call=recorded.append,
        agent_of=lambda: "agent",
        redactor=RegexRedactor(),
        truncate=5,
        on_delta=lambda *args: deltas.append(args),
    )
    out = asyncio.run(llm.complete(request))
    assert out.text == "ok response"
    call = recorded[-1]
    assert call.agent == "agent" and call.provider == "GoodProvider"
    assert call.model == "good-model"
    assert call.prompt_tokens == 4 and call.completion_tokens == 5
    assert call.parse_mode == "native" and call.available_tools == ["lookup", "direct"]
    assert call.response == "ok re…"
    assert call.temperature == 0.3 and call.max_tokens == 50
    assert call.prompt_hash == "hash" and call.error is None
    assert deltas and deltas[-1][0] == "ok response" and deltas[-1][3] is False

    # stream success with clipping and usage, plus delta error isolation
    recorded.clear()
    deltas.clear()

    def bad_delta(*args: Any) -> None:
        raise ValueError("delta fail")

    streamer = RecordingLLM(
        GoodProvider(
            stream_chunks=[
                LLMResponseChunk(text="abc"),
                LLMResponseChunk(text="defgh", usage={"completion_tokens": 7}),
            ]
        ),
        on_call=recorded.append,
        agent_of=lambda: "agent",
        truncate=4,
        on_delta=bad_delta,
    )

    async def collect() -> list[LLMResponseChunk]:
        return [chunk async for chunk in streamer.stream(request)]

    chunks = asyncio.run(collect())
    assert len(chunks) == 3
    stream_call = recorded[-1]
    assert stream_call.response.endswith("…")
    assert stream_call.completion_tokens == 7

    # complete failure records error and re-raises; recording is isolated
    recorded.clear()
    failing = RecordingLLM(
        GoodProvider(fail=True),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )
    with pytest.raises(ValueError, match="provider boom"):
        asyncio.run(failing.complete(request))
    assert recorded[-1].error == "provider boom"

    def explode(call: Any) -> None:
        raise ValueError("record fail")

    isolated = RecordingLLM(
        GoodProvider(fail=True), on_call=explode, agent_of=lambda: "a"
    )
    with pytest.raises(ValueError, match="provider boom"):
        asyncio.run(isolated.complete(request))

    # stream error records and re-raises
    recorded.clear()
    failing_stream = RecordingLLM(
        GoodProvider(stream_chunks=[LLMResponseChunk(text="x")], stream_fail=True),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )

    async def consume_bad() -> None:
        async for _ in failing_stream.stream(request):
            pass

    with pytest.raises(RuntimeError, match="stream boom"):
        asyncio.run(consume_bad())
    assert "stream boom" in (recorded[-1].error or "")

    # cancellation path
    recorded.clear()
    cancel_stream = RecordingLLM(
        GoodProvider(cancel=True),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )

    async def consume_cancel() -> None:
        async for _ in cancel_stream.stream(request):
            pass

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(consume_cancel())
    assert recorded[-1].error == "cancelled"


def test_tracer_composite_and_delivery() -> None:
    class Sink:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.traces: list[RunTrace] = []

        async def export(self, trace: RunTrace) -> None:
            if self.fail:
                raise RuntimeError("sink fail")
            self.traces.append(trace)

    ok = Sink()
    bad_sink = Sink(fail=True)
    store = Sink()
    direct = Sink()
    tracer = Tracer(sink=direct, store=store, sinks=[ok, bad_sink])
    trace = RunTrace(id="t1")
    asyncio.run(tracer.on_turn_end(trace))
    assert direct.traces and store.traces and ok.traces

    # tail sampling drops traces
    dropped = Tracer(sink=direct, sample=lambda t: False)
    before = len(direct.traces)
    asyncio.run(dropped.on_turn_end(trace))
    assert len(direct.traces) == before

    good = RecordingTracer()
    bad = BadTracer()
    comp = CompositeTracer([good, bad])
    assert comp.wants_llm_deltas is True
    comp.on_turn_begin("r", session_id="s", started_at=datetime.now(UTC))
    comp.on_generation_start("r", 2)
    comp.on_llm_delta("a", "s", "d", "p", "m", True)
    ev = Event(EventType.ARTIFACT_CREATED, Payload, "a1")
    comp.on_agent_start("agent", ev, [])
    comp.on_agent_retry("agent", 2, RuntimeError("x"))
    comp.on_tool_start("tool", {"x": 1})
    comp.on_tool_end(ToolRun(tool="tool", latency_ms=1.0, ok=True, chars=1))
    comp.on_commit(Commit(author="u", message="m", operations=[]))
    comp.on_span(AgentSpan(agent="a"))
    asyncio.run(comp.on_turn_end(trace))
    assert good.deltas and any(name == "turn_end" for name, _ in good.events)
    assert good_lifecycle_kinds(good.events) == 9


def good_lifecycle_kinds(events: list[tuple[str, Any]]) -> int:
    return len({name for name, _ in events})


def test_operation_kind_enum_is_wire_compatible() -> None:
    assert OperationKind.SANDBOX == "sandbox"
    assert OperationKind.EMBEDDING == "embedding"
    assert OperationKind.INDEX == "index"
    assert OperationKind.RETRIEVAL == "retrieval"

    op = OperationRun(kind=OperationKind.SANDBOX, name="sandbox.run")
    assert isinstance(op.kind, OperationKind)
    assert op.model_dump(mode="json")["kind"] == "sandbox"
    assert '"kind":"sandbox"' in op.model_dump_json()

    # Plain strings, legacy unknown kinds, and custom kinds stay accepted.
    plain = OperationRun(kind="sandbox")
    assert plain.kind == OperationKind.SANDBOX
    custom = OperationRun(kind="custom-op")
    assert custom.kind == "custom-op"
    assert (
        OperationRun.model_validate_json(custom.model_dump_json()).kind == "custom-op"
    )


def test_run_tracer_operations_refs_decisions_and_lifecycle() -> None:
    # no-op when disabled
    ctx0 = Context(resources=RuntimeResources())
    disabled = RunTracer(ctx0, None)
    assert disabled.enabled is False
    assert disabled.record_span(None, None, [], 1.0) is None  # type: ignore[arg-type]
    disabled.begin_turn(session_id="")
    disabled.decision(Decision(code="x"))
    disabled.generation_started(1)
    disabled.agent_started("a", None, [])  # type: ignore[arg-type]
    disabled.agent_retried("a", 1, RuntimeError("x"))
    disabled.tool_started("t", None)
    disabled.tool_ended(ToolRun(tool="t", latency_ms=1.0, ok=True, chars=0))
    disabled.committed(Commit(author="u", message="m", operations=[]))
    disabled.record_operation(kind="e", name="n", latency_ms=1.0)
    disabled._record_llm_delta("x", "p", "m", False)
    asyncio.run(disabled.end_turn(session_id="", duration_ms=1.0, outcome="ok"))

    # enabled run with redaction, limits, operations, llm deltas
    tracer = RecordingTracer(
        limits=TraceLimits(
            max_spans=2,
            max_refs_per_span=1,
            max_llm_calls_per_span=1,
            max_operations_per_span=1,
            max_data_chars=20,
            max_decisions=1,
        )
    )
    ctx = Context(
        resources=RuntimeResources(llm=GoodProvider(), redactor=RegexRedactor())
    )
    a1 = ctx.create(Payload(text="secret a@b.com"))
    a2 = ctx.create(Payload(text="target"))
    rt = RunTracer(ctx, tracer)
    assert rt.enabled and rt.data_char_limit == 20
    rt.invocation = Invocation(id="inv", idempotency_key="key", scope="scope")
    rt.begin_turn(
        session_id="sess",
        scope="ws",
        metadata={"user": "u"},
        parent_run_id="parent",
        branch="main",
        resumed_question_id="q-resumed",
    )
    assert isinstance(ctx.resources.llm, RecordingLLM)
    assert tracer.events[0][0] == "turn_begin"

    # task registration and agent attribution fallback
    rt.register_task(None, "x")
    rt.unregister_task(None)
    token = set_current_agent("agent")
    try:
        assert current_agent_name() == "agent"
    finally:
        reset_current_agent(token)
    # operations nesting + finish twice + error/attributes redaction
    token = set_current_agent("agent")
    try:
        outer = rt.start_operation(
            "root",
            "root",
            attributes={
                "email": "a@b.com",
                "list": [1, "a@b.com"],
                "nested": {"k": "v"},
            },
        )
        assert isinstance(outer, OperationScope)
        assert outer.id and outer.depth == 0 and outer.attributes
        inner = rt.start_operation("child", "child")
        assert inner.depth == 1 and inner.operation.parent_id == outer.id
        inner.finish(ok=False, error="bad a@b.com", attributes={"extra": "a@b.com"})
        inner.finish()  # idempotent
        outer.finish(error="x" * 100, attributes={"tail": "y"})
        rt.record_operation(
            kind="embedding",
            name="embed",
            latency_ms=2.0,
            error="e a@b.com",
            attributes={"email": "a@b.com"},
        )
        rt._record_llm_delta("hello", "p", "m", True)
        assert any("hello" in args[2] for args in tracer.deltas)
    finally:
        reset_current_agent(token)
    assert rt.truncated or rt._pending_ops.get("agent")

    # artifact refs, reads/writes and relation refs
    ref = rt.artifact_ref(a1.id, 1, "create", Payload(text="a@b.com"))
    assert ref.data_type == "Payload" and "REDACTED" in (ref.data or "")
    cached = rt.artifact_ref(a1.id, 1, "create", Payload(text="a@b.com"))
    assert cached.data == ref.data
    assert rt.artifact_ref("missing", 0, "read", None, data_type="T").data_type == "T"
    assert rt._type_name(a2.id, ctx) == "Payload"
    reads = rt.read_refs([CommitRead(artifact_id=a1.id, version=1)])
    assert reads and reads[0].artifact_id == a1.id
    patch = (
        Patch()
        .add(Create(Payload(text="new"), artifact_id="new1"))
        .add(Update(a2.id, Payload(text="upd")))
        .add(Link(a2.id, "derived_from", a1.id))
        .add(Unlink(a2.id, "derived_from", a1.id))
    )
    writes = rt.write_refs(
        patch,
        [
            Write(a2.id, 2, "update"),
            Write("new1", 1, "create"),
            Write(a1.id, 1, "read"),
        ],
        fallback_types={a1.id: "Fallback"},
    )
    assert len(writes) >= 1
    rels = rt.relation_refs(patch)
    assert (
        rels and rels[0].source_type == "Payload" and rels[0].target_type == "Payload"
    )
    assert rt.relation_refs(object()) == []  # type: ignore[arg-type]
    # ref cap truncates both writes and relations
    rt2 = RunTracer(
        ctx,
        RecordingTracer(limits=TraceLimits(max_refs_per_span=1, max_data_chars=None)),
    )
    rt2.begin_turn(session_id="s")
    assert rt2.write_refs(patch, [Write("a", 1, "x"), Write("b", 1, "x")])
    assert rt2.relation_refs(Patch().add(Link("a", "r", "b")).add(Link("a", "r", "c")))
    assert rt2.truncated
    assert rt2.write_refs(object(), []) == []  # type: ignore[arg-type]

    # decisions redacted and capped
    rt.decisions.clear()
    rt.decision(Decision(code="c", reason="a@b.com", detail={"x": "a@b.com"}))
    rt.decision(Decision(code="second"))
    assert len(rt.decisions) == 1 and "REDACTED" in rt.decisions[0].reason

    # lifecycle events + on_span
    rt.generation_started(3)
    ev = Event(EventType.ARTIFACT_CREATED, Payload, a1.id)
    rt.agent_started("agent", ev, [])
    rt.agent_retried("agent", 1, RuntimeError("retry"))
    rt.tool_started("tool", {"a": 1})
    rt.tool_ended(ToolRun(tool="tool", latency_ms=1.0, ok=True, chars=1))
    rt.committed(Commit(author="u", message="m", operations=[]))

    agent = SimpleNamespace(
        name="agent",
        consumes=[],
        steps=[],
        tools=[],
        priority=0,
    )
    rt._record_llm(
        __import__("reactifact.tracing.models", fromlist=["LLMCall"]).LLMCall(
            agent="agent", provider="p"
        )
    )
    rt._pending_llm["agent"].append(rt._pending_llm["agent"][0])
    rt._pending_ops["agent"] = [
        rt._pending_ops["agent"][0],
        rt._pending_ops["agent"][0],
    ]
    span = rt.record_span(
        agent,
        ev,
        [
            CommitRead(artifact_id=a1.id, version=1),
            CommitRead(artifact_id=a2.id, version=1),
        ],
        5.0,
        error=RuntimeError("agent a@b.com"),
        produces=[("main", 1, 2.0, datetime.now(UTC))],
        tools=[
            ToolRun(tool="t", latency_ms=1.0, ok=True, chars=0),
            ToolRun(tool="t2", latency_ms=1.0, ok=True, chars=0),
        ],
    )
    assert span is not None and span.agent == "agent"
    assert span.error and "REDACTED" in span.error
    assert rt.truncated
    # second span fills max_spans=2; third is dropped
    span2 = rt.record_span(agent, ev, [], 1.0)
    assert span2 is not None
    assert rt.record_span(agent, ev, [], 1.0) is None

    asyncio.run(rt.end_turn(session_id="sess", duration_ms=10.0, outcome="completed"))
    end_event = tracer.events[-1]
    assert end_event[0] == "turn_end"
    captured = tracer.trace
    assert captured is not None and captured.resumed_question_id == "q-resumed"
    assert "resumed question" in captured.to_text()
    # active trace reset, second end_turn still works
    asyncio.run(rt.end_turn(session_id="sess", duration_ms=1.0, outcome="ok"))


def test_run_tracer_bad_tracer_swallows_every_hook() -> None:
    ctx = Context(resources=RuntimeResources(llm=GoodProvider()))
    bad = BadTracer()
    rt = RunTracer(ctx, bad)
    rt.begin_turn(session_id="s")
    rt.generation_started(1)
    rt.agent_started("a", Event(EventType.ARTIFACT_CREATED, Payload, "a1"), [])
    rt.agent_retried("a", 1, RuntimeError("x"))
    rt.tool_started("t", None)
    rt.tool_ended(ToolRun(tool="t", latency_ms=1.0, ok=True, chars=0))
    rt.committed(Commit(author="u", message="m", operations=[]))
    agent = SimpleNamespace(name="a", consumes=[], steps=[], tools=[], priority=0)
    rt.record_span(
        agent,
        Event(EventType.ARTIFACT_CREATED, Payload, "a1"),
        [],
        1.0,
    )
    rt.record_operation(kind="e", name="n", latency_ms=1.0)
    rt._record_llm_delta("x", "p", "m", False)
    asyncio.run(rt.end_turn(session_id="s", duration_ms=1.0, outcome="ok"))
    # Bad tracer raises on on_turn_end, but is swallowed.


def test_tracer_background_export_flush_drop_and_close() -> None:
    class Sink:
        def __init__(self) -> None:
            self.seen: list[str] = []

        async def export(self, trace: RunTrace) -> None:
            self.seen.append(trace.id)

    async def scenario() -> None:
        sink = Sink()
        tracer = Tracer(sinks=[sink], background=True, background_queue_size=1)
        composite = CompositeTracer([tracer])
        await composite.on_turn_end(RunTrace(id="one"))
        await composite.on_turn_end(RunTrace(id="dropped"))
        await composite.flush()
        assert sink.seen == ["one"]
        await composite.on_turn_end(RunTrace(id="two"))
        await composite.aclose()
        assert sink.seen == ["one", "two"]
        # A second aclose is a no-op.
        await composite.aclose()

    asyncio.run(scenario())


def test_tracer_background_workers_parallel_flush() -> None:
    seen: list[str] = []

    class Sink:
        async def export(self, trace: RunTrace) -> None:
            await asyncio.sleep(0)
            seen.append(trace.id)

    async def scenario() -> None:
        sink = Sink()
        tracer = Tracer(sinks=[sink], background=True, background_workers=2)
        for rid in ("a", "b", "c"):
            await tracer.on_turn_end(RunTrace(id=rid))
        await tracer.flush()
        assert sorted(seen) == ["a", "b", "c"]
        assert len(tracer._background_tasks) == 2
        await tracer.aclose()

    asyncio.run(scenario())


def test_tracer_background_batches_exports_and_tracks_stats() -> None:
    class BatchSink:
        def __init__(self) -> None:
            self.batches: list[list[str]] = []

        async def export(self, trace: RunTrace) -> None:
            self.batches.append([trace.id])

        async def export_many(self, traces: list[RunTrace]) -> None:
            self.batches.append([trace.id for trace in traces])

    async def scenario() -> None:
        sink = BatchSink()
        tracer = Tracer(
            sinks=[sink],
            background=True,
            background_workers=1,
            background_batch_size=3,
        )
        for rid in ("a", "b", "c", "d"):
            await tracer.on_turn_end(RunTrace(id=rid))
        await tracer.flush()
        assert sink.batches == [["a", "b", "c"], ["d"]]
        stats = tracer.background_stats
        assert stats["enqueued"] == 4
        assert stats["exported"] == 4
        assert stats["failed"] == 0 and stats["dropped"] == 0
        assert stats["queued"] == 0 and stats["workers"] == 1
        await tracer.aclose()

    asyncio.run(scenario())


def test_tracer_background_batch_failure_falls_back_per_trace() -> None:
    class FlakyBatchSink:
        def __init__(self) -> None:
            self.singles: list[str] = []

        async def export_many(self, traces: list[RunTrace]) -> None:
            raise RuntimeError("batch failed")

        async def export(self, trace: RunTrace) -> None:
            self.singles.append(trace.id)

    async def scenario() -> None:
        sink = FlakyBatchSink()
        tracer = Tracer(sinks=[sink], background=True, background_batch_size=4)
        await tracer.on_turn_end(RunTrace(id="a"))
        await tracer.on_turn_end(RunTrace(id="b"))
        await tracer.flush()
        assert sorted(sink.singles) == ["a", "b"]
        assert tracer.background_stats["exported"] == 2
        await tracer.aclose()

    asyncio.run(scenario())


def test_trace_store_bulk_export_and_get(tmp_path) -> None:
    from reactifact.tracing import TraceStore

    store = TraceStore(str(tmp_path / "bulk.db"))

    async def scenario() -> None:
        try:
            traces = [RunTrace(id=f"r{i}", outcome="completed") for i in range(3)]
            await store.export_many(traces)
            assert (await store.query())["total"] == 3
            got = await store.get_many(["r2", "missing", "r0"])
            assert [trace.id for trace in got] == ["r2", "r0"]
        finally:
            store.close()

    asyncio.run(scenario())


def test_recording_llm_stream_records_tool_calls_and_wire_messages() -> None:
    class ToolStreamProvider(LLMProvider):
        async def complete(self, request: LLMRequest) -> LLMResponse:
            raise AssertionError("complete is not used")

        async def stream(self, request: LLMRequest):
            yield LLMResponseChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0,
                        id="call_1",
                        name="lookup",
                        arguments='{"q":',
                    )
                ]
            )
            yield LLMResponseChunk(
                tool_calls=[ToolCallDelta(index=0, arguments='"x"}')],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 5, "completion_tokens": 2},
            )

    recorded: list[Any] = []
    llm = RecordingLLM(
        ToolStreamProvider(),
        on_call=recorded.append,
        agent_of=lambda: "agent",
        redactor=RegexRedactor(),
    )
    messages = [
        {"role": "system", "content": "secret a@b.com"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "prev",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": '{"q":"y"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "prev", "content": "secret result"},
    ]
    request = LLMRequest(
        messages=[Message.user("hi")],
        extra={"messages": messages, "tools": [{"function": {"name": "lookup"}}]},
    )

    async def collect() -> list[LLMResponseChunk]:
        return [chunk async for chunk in llm.stream(request)]

    chunks = asyncio.run(collect())
    assert chunks[0].tool_calls[0].name == "lookup"
    call = recorded[-1]
    assert call.parse_mode == "native"
    assert call.tool_calls == [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "lookup", "arguments": '{"q":"x"}'},
        }
    ]
    assert call.prompt_tokens == 5 and call.completion_tokens == 2
    assert call.messages[0]["content"] == "secret [REDACTED:email]"
    assert call.messages[1]["tool_calls"][0]["id"] == "prev"
    assert call.messages[2]["tool_call_id"] == "prev"
    assert call.messages[2]["content"] == "secret result"


def test_recording_llm_complete_prefers_openai_wire_messages_for_trace() -> None:
    recorded: list[Any] = []
    llm = RecordingLLM(
        GoodProvider(),
        on_call=recorded.append,
        agent_of=lambda: "agent",
        truncate=5,
    )
    wire = [
        {"role": "system", "content": "long system text"},
        {"role": "user", "content": "user text"},
    ]
    request = LLMRequest(
        messages=[Message.user("typed only")],
        extra={"messages": wire},
    )
    asyncio.run(llm.complete(request))
    call = recorded[-1]
    assert len(call.messages) == 2
    assert call.messages[0] == {"role": "system", "content": "long …"}
    assert call.messages[1]["content"] == "user …"
