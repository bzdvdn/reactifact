import asyncio
import json
import re
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel
from reactifact import Consume, Context, Patch, RuntimeResources
from reactifact._group import Group
from reactifact._step import Step
from reactifact.providers import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMResponseChunk,
    Message,
)
from reactifact.runtime import Runtime
from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    CompositeTracer,
    LLMCall,
    OperationRun,
    RecordingLLM,
    RelationRef,
    RunTrace,
    StepRun,
    TraceLimits,
    Tracer,
    TraceStore,
)


def run(coro):
    return asyncio.run(coro)


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class ReplyLLM(LLMProvider):
    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            text='{"text":"привет"}',
            usage={"prompt_tokens": 12, "completion_tokens": 7},
        )

    async def stream(self, request):
        yield LLMResponse(text="")


class Greeter(Group):
    async def run(self, event, context):
        q = context.get(event.artifact_id)
        if q is None:
            return None
        return Patch().create(Answer(text="Привет!"))


class CountingQuestion(Question):
    """Counts model_dump calls to verify memoization."""

    dumps: int = 0

    def model_dump(self, *args, **kwargs):
        type(self).dumps += 1
        return super().model_dump(*args, **kwargs)


class Note(BaseModel):
    text: str


class Linker(Group):
    """Writes two artifacts and a provenance edge via the patch."""

    async def run(self, event, context):
        return (
            Patch()
            .create(Note(text="one"), id="note:1")
            .create(Note(text="two"), id="note:2")
            .link("note:1", "supported_by", "note:2")
        )


def test_trace_store_roundtrip(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    trace = RunTrace(
        id="abc",
        session_id="s1",
        outcome="completed",
        spans=[
            AgentSpan(
                agent="greeter",
                event_type="artifact_created",
                reads=[
                    ArtifactRef(
                        artifact_id="q1",
                        version=0,
                        op_type="read",
                        data_type="Question",
                        data='{"text":"hi"}',
                    )
                ],
                writes=[
                    ArtifactRef(
                        artifact_id="a1",
                        version=0,
                        op_type="create",
                        data_type="Answer",
                        data='{"text":"Привет!"}',
                    )
                ],
                latency_ms=12.5,
            )
        ],
    )
    run(store.export(trace))

    assert run(store.get("abc")) is not None
    assert run(store.get("nope")) is None
    assert run(store.query())["total"] == 1
    assert run(store.query(session_id="other"))["items"] == []
    assert run(store.query(session_id="s1"))["items"][0]["id"] == "abc"
    assert run(store.query(outcome="completed"))["total"] == 1
    assert run(store.query(outcome="failed"))["items"] == []


def test_trace_records_branch_and_parent_from_metadata(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="hi"))
    runtime.run(
        request={"trace_metadata": {"branch": "k8s", "parent_run_id": "root-run"}}
    )

    item = run(store.query())["items"][0]
    assert item["branch"] == "k8s"
    assert item["parent_run_id"] == "root-run"
    trace = run(store.get(item["id"]))
    assert trace is not None
    assert trace.branch == "k8s"
    assert trace.parent_run_id == "root-run"


def test_query_filters_branch_and_parent_and_children(tmp_path):
    store = TraceStore(str(tmp_path / "tree.db"))
    for trace in (
        RunTrace(id="root", branch="plan"),
        RunTrace(id="k8s", parent_run_id="root", branch="k8s"),
        RunTrace(id="gitlab", parent_run_id="root", branch="gitlab"),
    ):
        run(store.export(trace))

    by_branch = run(store.query(branch="k8s"))["items"]
    assert [item["id"] for item in by_branch] == ["k8s"]

    by_parent = run(store.query(parent_run_id="root"))["items"]
    assert {item["id"] for item in by_parent} == {"k8s", "gitlab"}

    children = run(store.children("root"))
    assert [item["id"] for item in children] == ["k8s", "gitlab"]
    assert children[0]["branch"] == "k8s"


def test_trace_store_roundtrips_nested_start_times(tmp_path):
    started = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    store = TraceStore(str(tmp_path / "nested.db"))
    trace = RunTrace(
        id="nested",
        spans=[
            AgentSpan(
                agent="a",
                produces=[
                    StepRun(
                        name="Emit", operations=1, latency_ms=2.0, started_at=started
                    )
                ],
                llm_calls=[
                    LLMCall(agent="a", step="Emit", latency_ms=3.0, started_at=started)
                ],
            )
        ],
    )
    run(store.export(trace))
    loaded = run(store.get("nested"))
    assert loaded is not None
    span = loaded.spans[0]
    assert span.produces[0].started_at == started
    assert span.llm_calls[0].started_at == started
    assert span.llm_calls[0].step == "Emit"


def test_runtime_records_spans_and_trace(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    tracer = Tracer(store=store)
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=tracer,
    )
    ctx.create(Question(text="привет"))
    asyncio.run(runtime.arun())

    traces = run(store.query())["items"]
    assert len(traces) == 1
    trace = run(store.get(traces[0]["id"]))
    assert trace is not None
    assert trace.outcome == "completed"
    # greeter span: read the question, created the answer
    greeter = next(s for s in trace.spans if s.agent == "Greeter")
    assert greeter.event_artifact_id == ctx.list_artifacts(Question)[0].id
    assert greeter.contract.consumes == ["Question"]
    assert greeter.contract.produces == []
    assert greeter.contract.tools == []
    assert any(
        r.artifact_id == ctx.list_artifacts(Question)[0].id for r in greeter.reads
    )
    # writes carry artifact data
    assert any(w.op_type == "create" for w in greeter.writes)
    assert greeter.latency_ms >= 0
    answers = ctx.list_artifacts(Answer)
    assert any(w.artifact_id == answers[0].id for w in greeter.writes)
    created = next(w for w in greeter.writes if w.op_type == "create")
    assert created.data_type == "Answer"
    assert created.data is not None and "Привет" in created.data


def test_runtime_records_which_produce_ran(tmp_path):
    class Emit(Step):
        produces = (Answer,)
        select = (Question,)

        async def run(self, call):
            call.effects.create(Answer(text="ok"))

    class NeverRuns(Step):
        produces = (Answer,)
        select = (Answer,)  # never matches the Question event

        async def run(self, call):
            call.effects.create(Answer(text="nope"))

    agent = Group(Group("writer", steps=[Emit(), NeverRuns()]), on=[Consume(Question)])
    store = TraceStore(str(tmp_path / "produce.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(ctx, groups=[agent], tracer=Tracer(store=store))
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    span = next(s for s in trace.spans if s.agent == "writer")
    assert span.event_artifact_type == "Question"
    assert [p.name for p in span.produces] == ["Emit"]
    assert span.produces[0].operations >= 1
    assert span.produces[0].started_at is not None
    assert span.contract.produces == ["Emit", "NeverRuns"]


def test_runtime_records_a_produce_that_raised(tmp_path):
    """A produce that blows up is the one a trace most needs to show: it must
    still appear in `span.produces` (with its partial operations), on the error
    span, under `isolate_errors=True`."""

    class Boom(Step):
        produces = (Answer,)
        select = (Question,)

        async def run(self, call):
            call.effects.create(Answer(text="partial"))
            raise RuntimeError("boom")

    agent = Group(Group("writer", steps=[Boom()]), on=[Consume(Question)])
    store = TraceStore(str(tmp_path / "boom.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx, groups=[agent], tracer=Tracer(store=store), isolate_errors=True
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    span = next(s for s in trace.spans if s.agent == "writer")
    assert span.error is not None and "boom" in span.error
    assert [p.name for p in span.produces] == ["Boom"]
    assert span.produces[0].operations >= 1


def test_span_keeps_a_string_event_artifact_type(tmp_path):
    """`Event.from_dict` falls back to the type *name* (a plain string) when a
    type isn't importable, so the span must record that name as-is rather than
    blanking it out."""
    from reactifact.events import Event, EventType
    from reactifact.tracing.tracer import RunTracer

    ctx = Context()
    run_tracer = RunTracer(ctx, Tracer())
    event = Event(EventType.ARTIFACT_CREATED, "Question", "a1")
    span = run_tracer.record_span(
        Group(Greeter(), on=[Consume(Question)]), event, [], 1.0
    )
    assert span is not None
    assert span.event_artifact_type == "Question"


def test_runtime_records_llm_calls(tmp_path):
    from reactifact.structured import structured_llm

    class AnswerBody(BaseModel):
        text: str

    class LlamAgent(Group):
        async def run(self, event, context):
            body = await structured_llm(
                context.resources.llm, schema=AnswerBody, user="привет"
            )
            return Patch().create(Answer(text=body.text if body else ""))

    store = TraceStore(str(tmp_path / "llm.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(LlamAgent(), on=[Consume(Question)])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    llam = next(s for s in trace.spans if s.agent == "LlamAgent")
    assert len(llam.llm_calls) == 1
    call = llam.llm_calls[0]
    assert call.agent == "LlamAgent"
    assert call.prompt_tokens == 12
    assert call.completion_tokens == 7
    assert call.latency_ms >= 0
    assert call.started_at is not None
    assert any("привет" in (m.get("content") or "") for m in call.messages)
    assert "привет" in call.response


def test_runtime_attributes_llm_call_to_its_step(tmp_path):
    from reactifact.structured import structured_llm

    class AnswerBody(BaseModel):
        text: str

    class LlamStep(Step):
        select = (Question,)
        produces = (Answer,)

        async def run(self, context: Context, question: Question) -> Answer:
            body = await structured_llm(
                context.resources.llm, schema=AnswerBody, user=question.text
            )
            return Answer(text=body.text if body else "")

    store = TraceStore(str(tmp_path / "llm-step.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group("stepper", steps=[LlamStep()])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    span = next(s for s in trace.spans if s.agent == "stepper")
    assert span.llm_calls[0].step == "LlamStep"


def test_runtime_without_tracer_still_works():
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(ctx, groups=[Group(Greeter(), on=[Consume(Question)])])
    ctx.create(Question(text="привет"))
    asyncio.run(runtime.arun())
    assert ctx.list_artifacts(Answer)


def test_composite_tracer_fans_out(tmp_path):
    store_a = TraceStore(str(tmp_path / "a.db"))
    store_b = TraceStore(str(tmp_path / "b.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=[Tracer(store=store_a), Tracer(store=store_b)],
    )
    ctx.create(Question(text="привет"))
    asyncio.run(runtime.arun())
    assert run(store_a.query())["total"] == 1
    assert run(store_b.query())["total"] == 1


class BoomSink:
    """A sink that is always unreachable (e.g. a down Langfuse)."""

    async def export(self, trace: RunTrace) -> None:
        raise RuntimeError("langfuse is down")


class CapturingSink:
    """Records the traces it received, to prove fan-out continued."""

    def __init__(self) -> None:
        self.traces: list[RunTrace] = []

    async def export(self, trace: RunTrace) -> None:
        self.traces.append(trace)


def test_failing_sink_does_not_break_the_run():
    """An unreachable sink is skipped; the run and healthy sinks still proceed."""
    ok = CapturingSink()
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=Tracer(sinks=[BoomSink(), ok]),
    )
    ctx.create(Question(text="привет"))

    assert asyncio.run(runtime.arun()) >= 1
    assert ctx.list_artifacts(Answer)  # business outcome still produced
    assert len(ok.traces) == 1  # the healthy sibling still got the trace


class BoomTracer(Tracer):
    """A custom tracer whose every callback raises."""

    def on_turn_begin(self, run_id, *, session_id, started_at) -> None:
        raise RuntimeError("boom")

    def on_span(self, span) -> None:
        raise RuntimeError("boom")

    async def on_turn_end(self, trace: RunTrace) -> None:
        raise RuntimeError("boom")


def test_failing_custom_tracer_does_not_break_the_run():
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=BoomTracer(),
    )
    ctx.create(Question(text="привет"))

    assert asyncio.run(runtime.arun()) >= 1
    assert ctx.list_artifacts(Answer)


def test_composite_tracer_isolates_a_failing_member():
    ok = CapturingSink()
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=[BoomTracer(), Tracer(sinks=[ok])],
    )
    ctx.create(Question(text="привет"))

    assert asyncio.run(runtime.arun()) >= 1
    assert len(ok.traces) == 1  # the second tracer still received the trace


def test_recording_llm_ignores_a_failing_recorder():
    """A raising `on_call` must not fail the wrapped LLM call."""

    def boom(call: LLMCall) -> None:
        raise RuntimeError("tracer is down")

    llm = RecordingLLM(ReplyLLM(), on_call=boom, agent_of=lambda: "agent")
    response = asyncio.run(llm.complete(LLMRequest(messages=[Message.user("hi")])))

    assert response.text == '{"text":"привет"}'


def test_trace_store_migrates_old_schema(tmp_path):
    """Old DB without the llm_calls column — migrated without data loss."""
    import sqlite3

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE runs (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '',
            started_at REAL NOT NULL, duration_ms REAL NOT NULL, outcome TEXT NOT NULL
        );
        CREATE TABLE spans (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
            agent TEXT NOT NULL, event_type TEXT NOT NULL DEFAULT '', latency_ms REAL NOT NULL DEFAULT 0,
            error TEXT, reads TEXT NOT NULL DEFAULT '[]', writes TEXT NOT NULL DEFAULT '[]'
        );
        """
    )
    conn.execute("INSERT INTO runs VALUES ('old', 's', 0, 1, 'completed')")
    conn.commit()
    conn.close()

    store = TraceStore(path)  # migration adds llm_calls
    assert run(store.get("old")) is not None  # the old trace is readable
    rows = store._conn.execute("PRAGMA table_info(spans)").fetchall()
    assert any(r[1] == "llm_calls" for r in rows)


def test_trace_memoizes_artifact_dump(tmp_path):
    """Two agents read one artifact — model_dump is called once (memo)."""
    CountingQuestion.dumps = 0

    class Greeter2(Group):
        async def run(self, event, context):
            return Patch().create(Answer(text="hi"))

    store = TraceStore(str(tmp_path / "memo.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[
            Group(Greeter2(), on=[Consume(CountingQuestion)]),
            Group(Greeter2(), on=[Consume(CountingQuestion)]),
        ],
        tracer=Tracer(store=store),
    )
    ctx.create(CountingQuestion(text="q"))
    CountingQuestion.dumps = 0  # content-addressing hashed it at create time
    asyncio.run(runtime.arun())

    assert CountingQuestion.dumps == 1


def test_trace_store_retention_prunes_oldest(tmp_path):
    store = TraceStore(str(tmp_path / "ret.db"), max_runs=2)
    for i in range(5):
        run(
            store.export(
                RunTrace(
                    id=f"r{i}",
                    session_id="s",
                    outcome="completed",
                    spans=[AgentSpan(agent="a")],
                )
            )
        )
    run(store.tag_runs(["r0", "r1"], "old"))

    items = run(store.query())["items"]
    ids = {item["id"] for item in items}
    assert ids == {"r3", "r4"}  # the last 2 remain
    assert run(store.get("r0")) is None
    # spans and tags of old traces are also removed
    spans = store._conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
    tags = store._conn.execute("SELECT COUNT(*) FROM run_tags").fetchone()[0]
    assert spans == 2  # one per r3/r4
    assert tags == 0


class FakeClient:
    """Captures POST requests instead of real HTTP (async, like httpx)."""

    def __init__(self):
        self.requests: list[tuple[str, dict]] = []

    async def post(self, url: str, json=None):
        self.requests.append((url, json or {}))


def test_langfuse_exports_trace_spans_and_llm():
    from reactifact.tracing import LangfuseTracer

    client = FakeClient()
    langfuse = LangfuseTracer(
        public_key="pk",
        secret_key="sk",
        host="http://langfuse.local",
        client=client,
    )
    run(
        langfuse.on_turn_end(
            RunTrace(
                id="tr",
                session_id="s1",
                outcome="completed",
                spans=[
                    AgentSpan(
                        agent="greeter",
                        event_type="artifact_created",
                        event_artifact_type="Question",
                        produces=[StepRun(name="Emit", operations=2, latency_ms=1.5)],
                        writes=[
                            ArtifactRef(
                                artifact_id="a1",
                                version=0,
                                op_type="create",
                                data_type="Answer",
                                data='{"t":"Привет!"}',
                            )
                        ],
                        llm_calls=[
                            LLMCall(
                                agent="greeter",
                                provider="fake",
                                model="m",
                                messages=[{"role": "user", "content": "hi"}],
                                response="ok",
                                prompt_tokens=3,
                                completion_tokens=2,
                            )
                        ],
                    )
                ],
            )
        )
    )

    # OTLP/HTTP: a single POST to the otel traces endpoint, not the deprecated
    # /api/public/traces + /api/public/observations REST ingestion (410/404 on
    # Langfuse v4, sunset on Cloud 2026-11-16).
    assert len(client.requests) == 1
    url, body = client.requests[0]
    assert url.endswith("/api/public/otel/v1/traces")
    assert langfuse._headers["x-langfuse-ingestion-version"] == "4"
    assert langfuse._headers["Authorization"].startswith("Basic ")

    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
    # root run span + agent span + produce child span + llm generation span
    assert len(spans) == 4
    by_name = {s["name"]: s for s in spans}

    def attr(span: dict, key: str):
        for a in span["attributes"]:
            if a["key"] == key:
                return a["value"]
        raise KeyError(key)

    root = by_name["reactifact run"]
    assert attr(root, "langfuse.session.id") == {"stringValue": "s1"}
    assert attr(root, "langfuse.observation.type") == {"stringValue": "span"}

    agent_span = by_name["greeter"]
    assert agent_span["parentSpanId"] == root["spanId"]
    assert attr(agent_span, "langfuse.observation.type") == {"stringValue": "span"}
    assert attr(agent_span, "langfuse.observation.metadata.event_artifact_type") == {
        "stringValue": "Question"
    }
    write_summary = json.loads(
        attr(agent_span, "langfuse.observation.metadata.write_summary")["stringValue"]
    )
    assert write_summary == {"Answer": 1}
    output = json.loads(attr(agent_span, "langfuse.observation.output")["stringValue"])
    assert output[0]["artifact_id"] == "a1"
    produces = json.loads(
        attr(agent_span, "langfuse.observation.metadata.produces")["stringValue"]
    )
    assert produces == [{"name": "Emit", "operations": 2, "latency_ms": 1.5}]

    # The produce is also a child observation, so Langfuse's waterfall shows it.
    produce_span = by_name["Emit"]
    assert produce_span["parentSpanId"] == agent_span["spanId"]
    assert attr(produce_span, "langfuse.observation.metadata.agent") == {
        "stringValue": "greeter"
    }
    assert attr(produce_span, "langfuse.observation.metadata.operations") == {
        "intValue": "2"
    }

    llm_span = by_name["llm:m"]
    assert llm_span["parentSpanId"] == agent_span["spanId"]
    assert attr(llm_span, "langfuse.observation.type") == {"stringValue": "generation"}
    assert attr(llm_span, "gen_ai.usage.input_tokens") == {"intValue": "3"}
    assert attr(llm_span, "gen_ai.usage.output_tokens") == {"intValue": "2"}
    assert attr(llm_span, "gen_ai.request.model") == {"stringValue": "m"}


def test_otlp_tracer_exports_vendor_neutral_spans():
    from reactifact.tracing import OTLPTracer

    client = FakeClient()
    tracer = OTLPTracer(
        endpoint="http://localhost:4318/v1/traces",
        service_name="my-app",
        client=client,
    )
    run(
        tracer.on_turn_end(
            RunTrace(
                id="tr",
                session_id="s1",
                outcome="completed",
                spans=[
                    AgentSpan(
                        agent="greeter",
                        event_type="artifact_created",
                        event_artifact_type="Question",
                        produces=[StepRun(name="Emit", operations=2, latency_ms=1.5)],
                        writes=[
                            ArtifactRef(
                                artifact_id="a1",
                                version=0,
                                op_type="create",
                                data_type="Answer",
                                data='{"t":"hi"}',
                            )
                        ],
                        llm_calls=[
                            LLMCall(
                                agent="greeter",
                                provider="fake",
                                model="m",
                                messages=[{"role": "user", "content": "hi"}],
                                response="ok",
                                prompt_tokens=3,
                                completion_tokens=2,
                            )
                        ],
                    )
                ],
            )
        )
    )

    assert len(client.requests) == 1
    url, body = client.requests[0]
    assert url == "http://localhost:4318/v1/traces"

    resource_spans = body["resourceSpans"][0]
    spans = resource_spans["scopeSpans"][0]["spans"]
    assert len(spans) == 3  # root run span + agent span + llm chat span

    def attr(node: dict, key: str):
        for a in node["attributes"]:
            if a["key"] == key:
                return a["value"]
        raise KeyError(key)

    assert attr(resource_spans["resource"], "service.name") == {"stringValue": "my-app"}
    # no langfuse.* keys anywhere — vendor-neutral only
    for span in spans:
        assert not any(a["key"].startswith("langfuse.") for a in span["attributes"])

    by_name = {s["name"]: s for s in spans}
    root = by_name["reactifact run"]
    assert attr(root, "reactifact.session.id") == {"stringValue": "s1"}

    agent_span = by_name["invoke_agent greeter"]
    assert agent_span["parentSpanId"] == root["spanId"]
    assert attr(agent_span, "gen_ai.agent.name") == {"stringValue": "greeter"}
    assert attr(agent_span, "reactifact.event_artifact_type") == {
        "stringValue": "Question"
    }
    assert attr(agent_span, "reactifact.produces") == {"stringValue": "Emit(2)"}

    llm_span = by_name["chat m"]
    assert llm_span["parentSpanId"] == agent_span["spanId"]
    assert attr(llm_span, "gen_ai.usage.input_tokens") == {"intValue": "3"}
    assert attr(llm_span, "gen_ai.usage.output_tokens") == {"intValue": "2"}
    assert attr(llm_span, "gen_ai.request.model") == {"stringValue": "m"}


def test_postgres_store_requires_pg_extra():
    """PostgresStore without psycopg installed fails honestly (pg extra)."""
    import importlib.util

    from reactifact.tracing import PostgresStore

    if importlib.util.find_spec("psycopg") is None:
        try:
            PostgresStore("postgresql://x")
        except (ImportError, ModuleNotFoundError):
            pass
        else:
            raise AssertionError("expected ImportError without psycopg")


def _basic(user: str, password: str) -> str:
    import base64

    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def test_children_endpoint_and_branch_filters(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "tree.db"))
    for trace in (
        RunTrace(id="root", branch="plan"),
        RunTrace(id="k8s", parent_run_id="root", branch="k8s"),
    ):
        run(store.export(trace))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    filtered = client.get("/api/traces", params={"branch": "k8s"}).json()
    assert [item["id"] for item in filtered["items"]] == ["k8s"]

    children = client.get("/api/traces/root/children").json()
    assert [item["id"] for item in children["items"]] == ["k8s"]


def test_trace_router_basic_auth(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "auth.db"))
    run(store.export(RunTrace(id="r1", session_id="s", outcome="completed")))
    app = FastAPI()
    app.include_router(create_trace_router(store, username="obs", password="secret"))
    client = TestClient(app)

    # without a header — 401
    assert client.get("/api/traces").status_code == 401
    assert client.get("/traces").status_code == 401
    # wrong password — 401
    assert (
        client.get(
            "/api/traces", headers={"Authorization": _basic("obs", "bad")}
        ).status_code
        == 401
    )
    # valid — 200 and data
    ok = client.get("/api/traces", headers={"Authorization": _basic("obs", "secret")})
    assert ok.status_code == 200
    assert ok.json()["total"] == 1


def test_trace_router_open_without_auth(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "open.db"))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    assert client.get("/api/traces").status_code == 200


def test_trace_router_openapi_schema_builds(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "schema.db"))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    # regression: the ``-> JSONResponse`` export handler used to make schema
    # generation raise on an unresolvable forward ref (no module-level import)
    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    assert "/api/traces/export" in spec.json()["paths"]


def test_trace_run_page_embeds_mermaid_diagram(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "diag.db"))
    run(
        store.export(
            RunTrace(
                id="r1",
                outcome="completed",
                duration_ms=12.0,
                spans=[
                    AgentSpan(agent="planner", event_type="ResearchTurn", writes=[])
                ],
            )
        )
    )
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    html = client.get("/traces/r1").text
    assert "__MERMAID__" not in html  # the placeholder was replaced
    assert "__RUN_ID__" not in html
    assert "loadDiagram" in html
    diagram = client.get("/api/traces/r1/diagram").json()
    assert "sequenceDiagram" in diagram["mermaid"]


def test_trace_run_page_embeds_provenance_graph(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.models import RelationRef
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "evg.db"))
    run(
        store.export(
            RunTrace(
                id="r1",
                outcome="completed",
                duration_ms=12.0,
                spans=[
                    AgentSpan(
                        agent="answerer",
                        event_type="Answer",
                        writes=[
                            {
                                "artifact_id": "a1",
                                "op_type": "create",
                                "data_type": "Answer",
                                "data": "{}",
                            },
                            {
                                "artifact_id": "c1",
                                "op_type": "create",
                                "data_type": "Claim",
                                "data": "{}",
                            },
                        ],
                        relations=[
                            RelationRef(
                                source_id="a1",
                                relation="supported_by",
                                target_id="c1",
                                source_type="Answer",
                                target_type="Claim",
                            )
                        ],
                    )
                ],
            )
        )
    )
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    html = client.get("/traces/r1").text
    assert "__MERMAID_GRAPH__" not in html
    assert "Evidence graph" in html
    assert "loadDiagram" in html
    diagram = client.get("/api/traces/r1/diagram").json()
    assert "supported_by" in diagram["provenance"]
    assert diagram["has_relations"] is True
    assert 'click N0 href "#artifact-' in diagram["provenance"]


def test_runtime_records_provenance_relations(tmp_path):
    store = TraceStore(str(tmp_path / "rels.db"))
    ctx = Context(resources=RuntimeResources())
    runtime = Runtime(
        ctx,
        groups=[Group(Linker(), on=[Consume(Question)])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="link me"))
    asyncio.run(runtime.arun())

    items = run(store.query())["items"]
    assert len(items) == 1
    loaded = run(store.get(items[0]["id"]))
    assert loaded is not None
    assert loaded.spans and loaded.spans[0].writes
    assert {write.data_type for write in loaded.spans[0].writes} == {"Note"}
    assert all(write.data for write in loaded.spans[0].writes)
    relations = loaded.spans[0].relations
    assert len(relations) == 1
    edge = relations[0]
    assert edge.source_id == "note:1"
    assert edge.relation == "supported_by"
    assert edge.target_id == "note:2"
    assert edge.source_type == "Note"
    assert edge.target_type == "Note"


def test_postgres_store_roundtrip(tmp_path):
    """Postgres async write+read against a real server (TEST_PG_DSN)."""
    import os

    import pytest
    from reactifact.tracing import PostgresStore

    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres trace integration")
    import psycopg  # noqa: F401  (ensure the extra is installed)

    store = PostgresStore(dsn)
    trace = RunTrace(
        id="pg-1",
        session_id="s",
        outcome="completed",
        spans=[
            AgentSpan(
                agent="greeter",
                event_type="artifact_created",
                produces=[StepRun(name="Emit", operations=2, latency_ms=1.5)],
                writes=[
                    ArtifactRef(
                        artifact_id="a1",
                        op_type="create",
                        data_type="Answer",
                        data='{"text":"hi"}',
                    )
                ],
                relations=[
                    RelationRef(
                        source_id="a1",
                        relation="supported_by",
                        target_id="c1",
                        source_type="Answer",
                        target_type="Claim",
                    )
                ],
            )
        ],
    )
    run(store.export(trace))
    assert run(store.get("pg-1")) is not None
    items = run(store.query(session_id="s"))["items"]
    assert any(i["id"] == "pg-1" for i in items)
    loaded = run(store.get("pg-1"))
    assert loaded is not None
    assert loaded.spans[0].relations[0].relation == "supported_by"


def test_postgres_export_with_retention_does_not_raise(tmp_path):
    """Retention must run on the still-open cursor (regression: InterfaceError)."""
    import os

    import pytest
    from reactifact.tracing import PostgresStore

    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        pytest.skip("TEST_PG_DSN not set — skipping Postgres trace integration")

    store = PostgresStore(dsn, max_runs=100_000)
    trace = RunTrace(
        id="pg-retention-1",
        session_id="pg-retention-test",
        outcome="completed",
        spans=[AgentSpan(agent="a")],
    )
    try:
        run(store.export(trace))
        assert run(store.get("pg-retention-1")) is not None
    finally:
        run(store.delete_session("pg-retention-test"))


def test_span_started_at_roundtrips(tmp_path):
    from datetime import UTC, datetime, timedelta

    store = TraceStore(str(tmp_path / "start.db"))
    start = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    run(
        store.export(
            RunTrace(
                id="s1",
                outcome="completed",
                started_at=start,
                spans=[
                    AgentSpan(
                        agent="a",
                        event_type="e",
                        latency_ms=40,
                        started_at=start + timedelta(milliseconds=10),
                    )
                ],
            )
        )
    )
    loaded = run(store.get("s1"))
    assert loaded is not None
    assert loaded.spans[0].started_at == start + timedelta(milliseconds=10)


def test_runtime_sets_span_start_within_the_run():
    """The runtime records each span's start (record time minus latency)."""
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    captured: list[RunTrace] = []

    class Sink:
        async def export(self, trace: RunTrace) -> None:
            captured.append(trace)

    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=Tracer(sinks=[Sink()]),
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    assert captured
    trace = captured[0]
    span = trace.spans[0]
    assert span.started_at is not None
    # started no earlier than the run, and the run's start is the turn begin.
    assert span.started_at >= trace.started_at


def test_trace_duration_is_in_milliseconds():
    """`RunTrace.duration_ms` must be ms, not the raw `time.monotonic()` seconds."""

    class Sleeper(Group):
        async def run(self, event, context):
            await asyncio.sleep(0.02)
            return Patch().create(Answer(text="ok"))

    captured: list[RunTrace] = []

    class Sink:
        async def export(self, trace: RunTrace) -> None:
            captured.append(trace)

    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Sleeper(), on=[Consume(Question)])],
        tracer=Tracer(sinks=[Sink()]),
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = captured[0]
    assert trace.duration_ms >= 15  # ~20 ms; seconds-as-ms would be ~0.02
    assert trace.spans[0].latency_ms >= 15


def test_sessions_aggregate_runs(tmp_path):
    store = TraceStore(str(tmp_path / "sess.db"))
    _seed_session(store, "a1", "chat-1", duration_ms=10)
    _seed_session(store, "a2", "chat-1", duration_ms=20)
    _seed_session(store, "b1", "chat-2", duration_ms=5)

    result = run(store.sessions())
    assert result["total"] == 2
    by_id = {s["session_id"]: s for s in result["items"]}
    assert by_id["chat-1"]["runs"] == 2
    assert by_id["chat-1"]["duration_ms"] == 30.0
    assert by_id["chat-2"]["runs"] == 1

    filtered = run(store.sessions(q="chat-2"))
    assert filtered["total"] == 1
    assert filtered["items"][0]["session_id"] == "chat-2"


def _seed_session(store: TraceStore, run_id: str, session_id: str, **kw) -> None:
    run(store.export(RunTrace(id=run_id, session_id=session_id, **kw)))


def test_recording_llm_copies_prompt_hash():
    from reactifact.providers import FakeLLM, LLMRequest, Message
    from reactifact.tracing import LLMCall, RecordingLLM

    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        FakeLLM('{"text":"x"}'),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )
    request = LLMRequest(messages=[Message.user("hi")], prompt_hash="abc123")
    asyncio.run(llm.complete(request))

    assert recorded[0].prompt_hash == "abc123"


def test_recording_llm_prompt_hash_defaults_empty():
    from reactifact.providers import FakeLLM, LLMRequest, Message
    from reactifact.tracing import LLMCall, RecordingLLM

    recorded: list[LLMCall] = []
    llm = RecordingLLM(FakeLLM("x"), on_call=recorded.append, agent_of=lambda: "a")
    asyncio.run(llm.complete(LLMRequest(messages=[Message.user("hi")])))
    assert recorded[0].prompt_hash == ""


def test_trace_pages_are_prefix_aware(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "prefix.db"))
    run(store.export(RunTrace(id="r1", session_id="s", outcome="completed")))
    app = FastAPI()
    app.include_router(create_trace_router(store), prefix="/ai")
    client = TestClient(app)

    listing = client.get("/ai/traces")
    assert listing.status_code == 200
    html = listing.text
    assert "__BASE__" not in html
    assert 'href="/ai/traces/assets/app.css"' in html
    assert 'href="/ai/traces/assets/favicon.svg"' in html
    assert 'href="/ai/traces"' in html
    assert 'href="/ai/sessions"' in html
    assert "'/ai/api/traces" in html
    assert "'/ai/api/columns" in html
    assert "'/ai/traces/'" in html

    sessions = client.get("/ai/sessions").text
    assert "__BASE__" not in sessions
    assert "'/ai/api/sessions" in sessions
    assert 'href="/ai/traces"' in sessions

    run_page = client.get("/ai/traces/r1").text
    assert "__BASE__" not in run_page
    assert "'/ai/api/traces/" in run_page
    assert 'href="/ai/traces/assets/app.css"' in run_page
    assert 'href="/ai/traces/assets/favicon.svg"' in run_page


def test_trace_pages_without_prefix_keep_root_paths(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "root.db"))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    html = client.get("/traces").text
    assert "__BASE__" not in html
    assert 'href="/traces/assets/app.css"' in html
    assert 'href="/traces/assets/favicon.svg"' in html
    assert "'/api/traces" in html


def test_trace_pages_honor_asgi_root_path(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "rootpath.db"))
    app = FastAPI(root_path="/ai")
    app.include_router(create_trace_router(store))
    client = TestClient(app)
    html = client.get("/traces").text
    assert "__BASE__" not in html
    assert 'href="/ai/traces/assets/app.css"' in html
    assert "'/ai/api/traces" in html


def test_trace_pages_stay_prefixed_when_prefix_contains_a_route_segment(tmp_path):
    """A mount prefix that itself contains ``/traces`` (or ``/sessions``) must
    not confuse the base: every absolute ref stays inside the prefix."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "tricky.db"))
    run(store.export(RunTrace(id="r1", session_id="s", outcome="completed")))
    for prefix in ("/api/traces", "/traces-app", "/sessions", "/traces"):
        app = FastAPI()
        app.include_router(create_trace_router(store), prefix=prefix)
        client = TestClient(app)
        for logical in ("/traces", "/sessions", "/traces/r1"):
            html = client.get(prefix + logical).text
            assert "__BASE__" not in html
            refs = re.findall(r'(?:href="|fetch\(\')(/[^"\'?]*)', html)
            assert all(u.startswith(prefix) for u in refs), (prefix, logical, refs[:5])


def test_runtime_records_tool_runs(tmp_path):
    from reactifact.tools import execute_tool, tool

    @tool
    async def lookup(q: str) -> str:
        """Look up a term."""
        return "found"

    class UsesTool(Step):
        produces = (Answer,)

        async def run(self, call):
            await execute_tool(lookup, {"q": "x"})
            call.effects.create(Answer(text="ok"))

    agent = Group(Group("tool-user", steps=[UsesTool()]), on=[Consume(Question)])
    store = TraceStore(str(tmp_path / "tools.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(ctx, groups=[agent], tracer=Tracer(store=store))
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    span = next(s for s in trace.spans if s.agent == "tool-user")
    assert len(span.tools) == 1
    assert span.tools[0].tool == "lookup"
    assert span.tools[0].ok is True
    assert span.tools[0].chars == len("found")
    assert span.tools[0].produce == "UsesTool"
    assert span.tools[0].output == "found"
    assert span.contract.consumes == ["Question"]
    assert span.contract.produces == ["UsesTool"]


def test_tool_args_are_opt_in_and_redacted(tmp_path):
    from reactifact.redaction import RegexRedactor
    from reactifact.tools import execute_tool, tool

    @tool
    async def lookup(q: str) -> str:
        """Look up a term."""
        return "found"

    class UsesTool(Step):
        produces = (Answer,)

        async def run(self, call):
            await execute_tool(lookup, {"q": "bob@example.com"})
            call.effects.create(Answer(text="ok"))

    agent = Group(Group("tool-user", steps=[UsesTool()]), on=[Consume(Question)])

    def _span(resources):
        store = TraceStore(str(tmp_path / f"{id(resources)}.db"))
        ctx = Context(resources=resources)
        runtime = Runtime(ctx, groups=[agent], tracer=Tracer(store=store))
        ctx.create(Question(text="hi"))
        asyncio.run(runtime.arun())
        trace = run(store.get(run(store.query())["items"][0]["id"]))
        assert trace is not None
        return next(s for s in trace.spans if s.agent == "tool-user")

    off = _span(RuntimeResources(llm=ReplyLLM()))
    assert off.tools[0].args is None
    assert off.tools[0].started_at is not None

    on = _span(
        RuntimeResources(
            llm=ReplyLLM(), record_tool_args=True, redactor=RegexRedactor()
        )
    )
    assert on.tools[0].args == {"q": "[REDACTED:email]"}


def test_langfuse_and_otlp_emit_tool_child_spans():
    from datetime import UTC, datetime, timedelta

    from reactifact.tools import ToolRun
    from reactifact.tracing import LangfuseTracer, OTLPTracer

    def attr(span, key):
        return next(a["value"] for a in span["attributes"] if a["key"] == key)

    start = datetime.now(UTC)
    span = AgentSpan(
        agent="a",
        started_at=start,
        tools=[
            ToolRun(
                tool="search",
                latency_ms=10.0,
                ok=True,
                chars=5,
                started_at=start + timedelta(milliseconds=2),
            )
        ],
    )
    trace = RunTrace(id="tr", spans=[span])

    client = FakeClient()
    langfuse = LangfuseTracer(
        public_key="pk", secret_key="sk", host="http://langfuse.local", client=client
    )
    run(langfuse.on_turn_end(trace))
    spans = client.requests[-1][1]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    tool_span = next(s for s in spans if s["name"] == "search")
    assert tool_span["parentSpanId"] == next(
        s["spanId"] for s in spans if s["name"] == "a"
    )
    assert attr(tool_span, "langfuse.observation.type") == {"stringValue": "tool"}

    client = FakeClient()
    otlp = OTLPTracer(endpoint="http://localhost:4318/v1/traces", client=client)
    run(otlp.on_turn_end(trace))
    spans = client.requests[-1][1]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    tool_span = next(s for s in spans if s["name"] == "execute_tool search")
    assert attr(tool_span, "gen_ai.operation.name") == {"stringValue": "execute_tool"}


# ---- streaming LLM recording ---------------------------------------------- #


class _StreamLLM(LLMProvider):
    """Yields `chunks`, then the terminal usage (if any)."""

    def __init__(
        self,
        chunks: list[str],
        usage: dict[str, int] | None = None,
        *,
        fail_after: int | None = None,
    ):
        self.chunks = chunks
        self.usage = usage or {}
        self.fail_after = fail_after

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text="".join(self.chunks), usage=self.usage)

    async def stream(self, request):
        for index, text in enumerate(self.chunks):
            if self.fail_after is not None and index == self.fail_after:
                raise RuntimeError("stream failed")
            yield LLMResponseChunk(
                text=text,
                usage=(
                    self.usage if index == len(self.chunks) - 1 and self.usage else None
                ),
            )


def _consume_stream(llm: RecordingLLM, request: LLMRequest):
    async def go():
        return [chunk async for chunk in llm.stream(request)]

    return asyncio.run(go())


def test_recording_llm_stream_records_one_call():
    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        _StreamLLM(["Hel", "lo"], usage={"prompt_tokens": 3, "completion_tokens": 2}),
        on_call=recorded.append,
        agent_of=lambda: "a",
        truncate=100,
    )
    request = LLMRequest(messages=[Message.user("hi")], prompt_hash="p1")

    chunks = _consume_stream(llm, request)

    assert "".join(chunk.text for chunk in chunks) == "Hello"
    assert len(recorded) == 1
    call = recorded[0]
    assert call.agent == "a"
    assert call.response == "Hello"
    assert call.prompt_tokens == 3
    assert call.completion_tokens == 2
    assert call.prompt_hash == "p1"
    assert call.started_at is not None
    assert call.latency_ms >= 0


def test_recording_llm_stream_records_error_and_reraises():
    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        _StreamLLM(["par", "tial"], fail_after=1),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )

    with pytest.raises(RuntimeError, match="stream failed"):
        _consume_stream(llm, LLMRequest(messages=[Message.user("hi")]))

    assert len(recorded) == 1
    assert recorded[0].response == "par"
    assert "RuntimeError" in (recorded[0].error or "")


def test_recording_llm_stream_truncates_response():
    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        _StreamLLM(["abc", "def"]),
        on_call=recorded.append,
        agent_of=lambda: "a",
        truncate=5,
    )

    _consume_stream(llm, LLMRequest(messages=[Message.user("hi")]))

    assert recorded[0].response == "abcde…"


def test_recording_llm_stream_records_on_early_close():
    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        _StreamLLM(["one", "two"]),
        on_call=recorded.append,
        agent_of=lambda: "a",
    )

    async def go():
        stream = llm.stream(LLMRequest(messages=[Message.user("hi")]))
        first = await stream.__anext__()
        await stream.aclose()
        return first

    first = asyncio.run(go())

    assert first.text == "one"
    assert len(recorded) == 1
    assert recorded[0].response == "one"


def test_recording_llm_stream_writes_once_for_many_chunks():
    recorded: list[LLMCall] = []
    llm = RecordingLLM(
        _StreamLLM(["x"] * 10_000),
        on_call=recorded.append,
        agent_of=lambda: "a",
        truncate=None,
    )

    _consume_stream(llm, LLMRequest(messages=[Message.user("hi")]))

    assert len(recorded) == 1


def test_recording_llm_stream_ignores_a_failing_recorder():
    def boom(call: LLMCall) -> None:
        raise RuntimeError("tracer is down")

    llm = RecordingLLM(_StreamLLM(["ok"]), on_call=boom, agent_of=lambda: "a")

    chunks = _consume_stream(llm, LLMRequest(messages=[Message.user("hi")]))

    assert "".join(chunk.text for chunk in chunks) == "ok"


def test_runtime_records_streamed_llm_calls(tmp_path):
    class StreamStep(Step):
        select = (Question,)
        produces = (Answer,)

        async def run(self, context: Context, question: Question) -> Answer:
            llm = context.resources.llm
            assert llm is not None
            request = LLMRequest(messages=[Message.user(question.text)])
            text = "".join([chunk.text async for chunk in llm.stream(request)])
            return Answer(text=text)

    store = TraceStore(str(tmp_path / "stream.db"))
    ctx = Context(
        resources=RuntimeResources(
            llm=_StreamLLM(
                ["he", "llo"],
                usage={"prompt_tokens": 4, "completion_tokens": 2},
            )
        )
    )
    runtime = Runtime(
        ctx,
        groups=[Group("streamer", steps=[StreamStep()])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    span = next(s for s in trace.spans if s.agent == "streamer")
    assert len(span.llm_calls) == 1
    call = span.llm_calls[0]
    assert call.response == "hello"
    assert call.prompt_tokens == 4
    assert call.completion_tokens == 2


# ---- lifecycle observer hooks --------------------------------------------- #


class _EventTracer(Tracer):
    def __init__(self):
        super().__init__()
        self.events: list[tuple[str, str]] = []

    def on_turn_begin(self, run_id, *, session_id, started_at):
        self.events.append(("run_start", run_id))

    def on_agent_start(self, agent, event, reads):
        self.events.append(("agent_start", agent.name))

    def on_tool_start(self, tool, args):
        self.events.append(("tool_start", tool))

    def on_tool_end(self, run):
        self.events.append(("tool_end", run.tool))

    def on_commit(self, commit):
        self.events.append(("commit", commit.author))

    def on_span(self, span):
        self.events.append(("span", span.agent))

    async def on_turn_end(self, trace):
        self.events.append(("run_end", trace.id))


def test_runtime_emits_lifecycle_hooks_in_order():
    from reactifact.tools import execute_tool, tool

    @tool
    async def echo(text: str) -> str:
        "Echo the text back."
        return text

    class ToolStep(Step):
        select = (Question,)
        produces = (Answer,)

        async def run(self, context: Context, question: Question) -> Answer:
            output = await execute_tool(echo, {"text": question.text})
            return Answer(text=output.text)

    tracer = _EventTracer()
    ctx = Context()
    runtime = Runtime(
        ctx,
        groups=[Group("tooler", steps=[ToolStep()])],
        tracer=tracer,
    )
    ctx.create(Question(text="hi"))

    asyncio.run(runtime.arun())

    assert [name for name, _ in tracer.events] == [
        "run_start",
        "agent_start",
        "tool_start",
        "tool_end",
        "span",
        "commit",
        "run_end",
    ]


def test_lifecycle_hook_error_does_not_fail_the_run():
    class BoomTracer(Tracer):
        def on_agent_start(self, agent, event, reads):
            raise RuntimeError("observer is down")

    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=BoomTracer(),
    )
    ctx.create(Question(text="hi"))

    assert asyncio.run(runtime.arun()) >= 1
    assert ctx.list_artifacts(Answer)


# ---- trace scope / metadata ------------------------------------------------ #


def test_trace_scope_and_metadata_roundtrip(tmp_path):
    store = TraceStore(str(tmp_path / "scope.db"))
    run(
        store.export(
            RunTrace(
                id="r1",
                session_id="s1",
                scope="ws1",
                metadata={"user_id": "u1"},
            )
        )
    )
    run(store.export(RunTrace(id="r2", session_id="s2", scope="ws2")))

    page = run(store.query(scope="ws1"))
    assert [item["id"] for item in page["items"]] == ["r1"]
    assert page["items"][0]["scope"] == "ws1"
    assert page["items"][0]["metadata"] == {"user_id": "u1"}

    trace = run(store.get("r1"))
    assert trace is not None
    assert trace.scope == "ws1"
    assert trace.metadata == {"user_id": "u1"}

    sessions = run(store.sessions(scope="ws1"))
    assert [item["session_id"] for item in sessions["items"]] == ["s1"]


def test_runtime_stamps_scope_and_metadata_from_request(tmp_path):
    store = TraceStore(str(tmp_path / "runtime-scope.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=Tracer(store=store),
    )
    ctx.create(Question(text="hi"))

    asyncio.run(
        runtime.arun(
            request={
                "workspace_id": "ws1",
                "trace_metadata": {"user_id": "u1", "agent_version": "v3"},
            }
        )
    )

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    assert trace.scope == "ws1"
    assert trace.metadata == {"user_id": "u1", "agent_version": "v3"}


def test_runtime_explicit_trace_scope_wins(tmp_path):
    store = TraceStore(str(tmp_path / "explicit-scope.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(
        ctx,
        groups=[Group(Greeter(), on=[Consume(Question)])],
        tracer=Tracer(store=store),
        trace_scope="ws-explicit",
    )
    ctx.create(Question(text="hi"))

    asyncio.run(runtime.arun(request={"workspace_id": "ws-request"}))

    trace = run(store.get(run(store.query())["items"][0]["id"]))
    assert trace is not None
    assert trace.scope == "ws-explicit"


def test_trace_favicon_is_served(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "favicon.db"))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    response = client.get("/traces/assets/favicon.svg")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in response.text


def test_trace_provenance_graph_caps_nodes_and_shortens_ids():
    from reactifact.viz import trace_provenance_graph

    trace = RunTrace(
        id="caps",
        outcome="completed",
        spans=[
            AgentSpan(
                agent="answerer",
                writes=[
                    {
                        "artifact_id": f"answer-{index}-1234567890abcdef",
                        "op_type": "create",
                        "data_type": "Answer",
                        "data": "{}",
                    }
                    for index in range(4)
                ],
                relations=[
                    RelationRef(
                        source_id="answer-0-1234567890abcdef",
                        relation="supported_by",
                        target_id="answer-1-1234567890abcdef",
                        source_type="Answer",
                        target_type="Answer",
                    ),
                    RelationRef(
                        source_id="answer-1-1234567890abcdef",
                        relation="supported_by",
                        target_id="answer-2-1234567890abcdef",
                        source_type="Answer",
                        target_type="Answer",
                    ),
                ],
            )
        ],
    )

    source, truncated = trace_provenance_graph(trace, max_nodes=2, max_edges=1)
    assert truncated is True
    assert "…90abcdef" in source
    assert source.count("-->") == 1
    assert source.count('N0["') == 1
    assert source.count('N1["') == 1
    assert 'N2["' not in source


def test_trace_diagram_sequence_source_is_optional(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from reactifact.tracing.web import create_trace_router

    store = TraceStore(str(tmp_path / "seq.db"))
    run(
        store.export(
            RunTrace(id="r1", outcome="completed", spans=[AgentSpan(agent="a")])
        )
    )
    app = FastAPI()
    app.include_router(create_trace_router(store))
    client = TestClient(app)

    full = client.get("/api/traces/r1/diagram").json()
    assert "sequenceDiagram" in full["mermaid"]

    lazy = client.get("/api/traces/r1/diagram?sequence=false").json()
    assert lazy["mermaid"] == ""
    assert "flowchart" in lazy["provenance"]


class TraceBody(BaseModel):
    text: str


async def _two_llm_calls(context: Context):
    from reactifact.structured import structured_llm

    return await asyncio.gather(
        structured_llm(context.resources.llm, schema=TraceBody, user="one"),
        structured_llm(context.resources.llm, schema=TraceBody, user="two"),
    )


def _body_text(bodies) -> str:
    return "|".join(body.text if body is not None else "" for body in bodies)


def _run_and_trace(agents, tmp_path, name):
    store = TraceStore(str(tmp_path / f"{name}.db"))
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(ctx, groups=agents, tracer=Tracer(store=store))
    ctx.create(Question(text="hi"))
    asyncio.run(runtime.arun())
    trace_id = run(store.query())["items"][0]["id"]
    trace = run(store.get(trace_id))
    assert trace is not None
    return runtime, trace


class GatherStep(Step):
    select = (Question,)
    produces = (Answer,)

    async def run(self, context: Context, question: Question) -> Answer:
        return Answer(text=_body_text(await _two_llm_calls(context)))


def test_gather_child_tasks_are_attributed_to_the_agent(tmp_path):
    runtime, trace = _run_and_trace(
        [Group("gatherer", steps=[GatherStep()])], tmp_path, "gather"
    )

    span = next(s for s in trace.spans if s.agent == "gatherer")
    assert len(span.llm_calls) == 2
    assert {call.agent for call in span.llm_calls} == {"gatherer"}
    assert len(trace.llm_calls) == 2
    assert sum(call.prompt_tokens for call in trace.llm_calls) == 24
    assert sum(call.completion_tokens for call in trace.llm_calls) == 14
    assert runtime._trace._pending_llm == {}


class CreateTaskStep(Step):
    select = (Question,)
    produces = (Answer,)

    async def run(self, context: Context, question: Question) -> Answer:
        from reactifact.structured import structured_llm

        async def one(user: str):
            return await structured_llm(
                context.resources.llm, schema=TraceBody, user=user
            )

        first, second = await asyncio.gather(
            asyncio.create_task(one("one")),
            asyncio.create_task(one("two")),
        )
        return Answer(text=_body_text((first, second)))


def test_create_task_children_are_attributed(tmp_path):
    _, trace = _run_and_trace(
        [Group("creator", steps=[CreateTaskStep()])], tmp_path, "create_task"
    )

    span = next(s for s in trace.spans if s.agent == "creator")
    assert len(span.llm_calls) == 2
    assert {call.agent for call in span.llm_calls} == {"creator"}


class TaskGroupStep(Step):
    select = (Question,)
    produces = (Answer,)

    async def run(self, context: Context, question: Question) -> Answer:
        from reactifact.structured import structured_llm

        bodies: list[TraceBody | None] = []

        async def one(user: str):
            bodies.append(
                await structured_llm(context.resources.llm, schema=TraceBody, user=user)
            )

        async with asyncio.TaskGroup() as group:
            group.create_task(one("one"))
            group.create_task(one("two"))
        return Answer(text=_body_text(bodies))


def test_task_group_children_are_attributed(tmp_path):
    _, trace = _run_and_trace(
        [Group("grouped", steps=[TaskGroupStep()])], tmp_path, "task_group"
    )

    span = next(s for s in trace.spans if s.agent == "grouped")
    assert len(span.llm_calls) == 2
    assert {call.agent for call in span.llm_calls} == {"grouped"}


class GatherAgentA(Group):
    async def run(self, event, context):
        await _two_llm_calls(context)
        return Patch().create(Answer(text="A"))


class GatherAgentB(Group):
    async def run(self, event, context):
        await _two_llm_calls(context)
        return Patch().create(Answer(text="B"))


def test_parallel_agents_keep_separate_attribution(tmp_path):
    _, trace = _run_and_trace(
        [
            Group(GatherAgentA(), on=[Consume(Question)]),
            Group(GatherAgentB(), on=[Consume(Question)]),
        ],
        tmp_path,
        "parallel_agents",
    )

    spans = {span.agent: span for span in trace.spans}
    assert set(spans) == {"GatherAgentA", "GatherAgentB"}
    for name, span in spans.items():
        assert len(span.llm_calls) == 2
        assert {call.agent for call in span.llm_calls} == {name}


class FailingStep(Step):
    select = (Question,)
    produces = (Answer,)

    async def run(self) -> None:
        raise RuntimeError("boom")


class FallbackLLMStep(Step):
    produces = (Answer,)

    async def run(self, context: Context) -> Answer:
        from reactifact.structured import structured_llm

        body = await structured_llm(
            context.resources.llm, schema=TraceBody, user="fallback"
        )
        return Answer(text=body.text if body is not None else "")


def test_fallback_llm_call_is_attributed(tmp_path):
    _, trace = _run_and_trace(
        [
            Group(
                "fallbacker",
                steps=[FailingStep()],
                fallback=FallbackLLMStep(),
            )
        ],
        tmp_path,
        "fallback",
    )

    span = next(s for s in trace.spans if s.agent == "fallbacker")
    assert len(span.llm_calls) == 1
    assert span.llm_calls[0].agent == "fallbacker"


class DeltaTracer(Tracer):
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    @property
    def wants_llm_deltas(self) -> bool:
        return True

    def on_llm_delta(
        self,
        agent: str,
        step: str,
        delta: str,
        provider: str,
        model: str,
        streamed: bool,
    ) -> None:
        self.seen.append((agent, delta))


def test_llm_delta_from_child_task_reports_the_agent():
    tracer = DeltaTracer()
    ctx = Context(resources=RuntimeResources(llm=ReplyLLM()))
    runtime = Runtime(ctx, groups=[Group("delta", steps=[GatherStep()])], tracer=tracer)
    ctx.create(Question(text="hi"))

    asyncio.run(runtime.arun())

    assert len(tracer.seen) == 2
    assert {agent for agent, _ in tracer.seen} == {"delta"}


class _RawToolLLM(LLMProvider):
    def __init__(self, response: LLMResponse) -> None:
        self.response = response

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return self.response

    async def stream(self, request: LLMRequest):
        yield LLMResponseChunk(text="")


def test_recording_llm_captures_available_tools_and_request_params():
    response = LLMResponse(
        text="",
        raw={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "search", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        },
        usage={"prompt_tokens": 3, "completion_tokens": 2},
    )
    calls: list[LLMCall] = []
    recording = RecordingLLM(_RawToolLLM(response), calls.append, lambda: "agent")
    request = LLMRequest(
        messages=[Message("user", "hi")],
        temperature=0.2,
        max_tokens=128,
        response_format={"type": "json_object"},
        extra={
            "tools": [
                {"type": "function", "function": {"name": "search"}},
                {"type": "function", "function": {"name": "read"}},
            ]
        },
    )

    asyncio.run(recording.complete(request))

    call = calls[0]
    assert call.available_tools == ["search", "read"]
    assert call.tool_calls[0]["id"] == "c1"
    assert call.parse_mode == "native"
    assert call.temperature == 0.2
    assert call.max_tokens == 128
    assert call.response_format == {"type": "json_object"}


def test_recording_llm_marks_textual_tool_markup():
    response = LLMResponse(
        text='<tool_call>{"name": "search", "arguments": {}}</tool_call>'
    )
    calls: list[LLMCall] = []
    recording = RecordingLLM(_RawToolLLM(response), calls.append, lambda: "agent")

    asyncio.run(recording.complete(LLMRequest(messages=[Message("user", "hi")])))

    assert calls[0].parse_mode == "textual"
    assert calls[0].tool_calls == []


def test_composite_tracer_is_a_tracer_and_keeps_limits():
    composite = CompositeTracer([Tracer()], limits=TraceLimits(max_spans=1))

    assert isinstance(composite, Tracer)
    assert composite.limits.max_spans == 1
    runtime = Runtime(Context(), tracer=composite)
    assert runtime._trace._max_spans == 1


def test_knowledge_wrappers_record_embedding_and_index_operations():
    from reactifact.knowledge import Chunk, HashEmbedder, MemoryIndex
    from reactifact.observe import instrument_embedder, instrument_indexer
    from reactifact.tracing.tracer import (
        RunTracer,
        reset_current_agent,
        set_current_agent,
    )

    ctx = Context()
    run_tracer = RunTracer(ctx, Tracer())
    run_tracer.begin_turn(session_id="s")
    agent_token = set_current_agent("rag")

    embedder = instrument_embedder(HashEmbedder(dimensions=4))
    index = instrument_indexer(MemoryIndex())
    chunk = Chunk(text="hello", source_uri="a", metadata={"kind": "note"})

    vector = asyncio.run(embedder.embed(chunk))
    asyncio.run(index.upsert(chunk, vector, source_id="s", artifact_hash="h"))
    asyncio.run(
        index.search(
            vector,
            top_k=1,
            filters={"kind": "note"},
            principals=["u1"],
            source_id="s",
        )
    )
    reset_current_agent(agent_token)

    from reactifact.events import Event, EventType

    span = run_tracer.record_span(
        Group("rag"),
        Event(EventType.ARTIFACT_CREATED, "Chunk", "a"),
        [],
        1.0,
    )

    assert span is not None
    assert [op.kind for op in span.operations] == [
        "embedding",
        "index",
        "index",
    ]
    assert all(op.agent == "rag" for op in span.operations)
    assert span.operations[0].attributes["dimensions"] == 4
    assert span.operations[0].attributes["provider_signature"] == "default:4"
    assert span.operations[2].attributes["hits"] == 1
    assert span.operations[2].attributes["filters"] == {"kind": "note"}
    assert span.operations[2].attributes["principals_count"] == 1
    assert span.operations[2].attributes["source_id"] == "s"
    assert run_tracer._pending_ops == {}


def test_trace_store_roundtrips_operations(tmp_path):
    store = TraceStore(str(tmp_path / "ops.db"))
    trace = RunTrace(
        id="ops",
        session_id="s",
        spans=[
            AgentSpan(
                agent="rag",
                operations=[
                    OperationRun(
                        agent="rag",
                        step="Retrieve",
                        kind="retrieval",
                        name="knowledge.query",
                        latency_ms=12.5,
                        attributes={"hits": 2, "query": "refund"},
                    )
                ],
            )
        ],
    )

    asyncio.run(store.export(trace))
    loaded = asyncio.run(store.get("ops"))

    assert loaded is not None
    assert loaded.operations[0].kind == "retrieval"
    assert loaded.operations[0].attributes["hits"] == 2


def test_langfuse_exports_operations_and_llm_tool_surface():
    from reactifact.tracing import LangfuseTracer

    client = FakeClient()
    tracer = LangfuseTracer(
        public_key="pk",
        secret_key="sk",
        host="http://langfuse.local",
        client=client,
    )
    run(
        tracer.on_turn_end(
            RunTrace(
                id="tr-ops",
                outcome="completed",
                spans=[
                    AgentSpan(
                        agent="rag",
                        operations=[
                            OperationRun(
                                agent="rag",
                                step="Retrieve",
                                kind="retrieval",
                                name="knowledge.query",
                                id="op:1",
                                latency_ms=12.5,
                                attributes={"query": "refund", "hits": 2},
                            ),
                            OperationRun(
                                agent="rag",
                                step="Retrieve",
                                kind="index",
                                name="MemoryIndex.search",
                                id="op:2",
                                parent_id="op:1",
                                depth=1,
                                latency_ms=1.5,
                            ),
                        ],
                        llm_calls=[
                            LLMCall(
                                agent="rag",
                                provider="fake",
                                model="m",
                                available_tools=["search"],
                                tool_calls=[
                                    {"id": "c1", "name": "search", "arguments": "{}"}
                                ],
                                parse_mode="native",
                                temperature=0.2,
                                max_tokens=100,
                                response_format={"type": "json_object"},
                            )
                        ],
                    )
                ],
            )
        )
    )

    _, body = client.requests[0]
    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
    by_name = {s["name"]: s for s in spans}

    def attr(span: dict, key: str):
        for a in span["attributes"]:
            if a["key"] == key:
                return a["value"]
        raise KeyError(key)

    agent = by_name["rag"]
    summary = json.loads(
        attr(agent, "langfuse.observation.metadata.operations")["stringValue"]
    )
    assert [item["name"] for item in summary] == [
        "knowledge.query",
        "MemoryIndex.search",
    ]

    op = by_name["retrieval:knowledge.query"]
    assert op["parentSpanId"] == agent["spanId"]
    child = by_name["index:MemoryIndex.search"]
    assert child["parentSpanId"] == op["spanId"]
    assert attr(child, "langfuse.observation.metadata.operation_depth") == {
        "intValue": "1"
    }
    assert attr(op, "langfuse.observation.metadata.operation_kind") == {
        "stringValue": "retrieval"
    }
    assert attr(op, "langfuse.observation.metadata.operation_name") == {
        "stringValue": "knowledge.query"
    }
    assert json.loads(
        attr(op, "langfuse.observation.metadata.attributes")["stringValue"]
    ) == {"query": "refund", "hits": 2}

    llm = by_name["llm:m"]
    assert json.loads(
        attr(llm, "langfuse.observation.metadata.available_tools")["stringValue"]
    ) == ["search"]
    assert (
        json.loads(
            attr(llm, "langfuse.observation.metadata.tool_calls")["stringValue"]
        )[0]["name"]
        == "search"
    )
    assert attr(llm, "langfuse.observation.metadata.parse_mode") == {
        "stringValue": "native"
    }
    assert attr(llm, "gen_ai.request.temperature") == {"doubleValue": 0.2}
    assert attr(llm, "gen_ai.request.max_tokens") == {"intValue": "100"}
    assert json.loads(attr(llm, "gen_ai.request.response_format")["stringValue"]) == {
        "type": "json_object"
    }


def test_otlp_exports_operations_and_llm_tool_surface():
    from reactifact.tracing import OTLPTracer

    client = FakeClient()
    tracer = OTLPTracer(
        endpoint="http://localhost:4318/v1/traces",
        client=client,
    )
    run(
        tracer.on_turn_end(
            RunTrace(
                id="tr-ops",
                outcome="completed",
                spans=[
                    AgentSpan(
                        agent="rag",
                        operations=[
                            OperationRun(
                                agent="rag",
                                kind="retrieval",
                                name="knowledge.query",
                                id="op:1",
                                latency_ms=4.5,
                            ),
                            OperationRun(
                                agent="rag",
                                kind="embedding",
                                name="HashEmbedder.embed_batch",
                                id="op:2",
                                parent_id="op:1",
                                depth=1,
                                latency_ms=3.5,
                                attributes={"texts": 1, "dimensions": 8},
                            ),
                        ],
                        llm_calls=[
                            LLMCall(
                                agent="rag",
                                provider="fake",
                                model="m",
                                available_tools=["search"],
                                tool_calls=[{"id": "c1", "name": "search"}],
                                parse_mode="textual",
                                temperature=0.0,
                                max_tokens=50,
                            )
                        ],
                    )
                ],
            )
        )
    )

    _, body = client.requests[0]
    spans = body["resourceSpans"][0]["scopeSpans"][0]["spans"]
    by_name = {s["name"]: s for s in spans}

    def attr(node: dict, key: str):
        for a in node["attributes"]:
            if a["key"] == key:
                return a["value"]
        raise KeyError(key)

    agent = by_name["invoke_agent rag"]
    operations = json.loads(attr(agent, "reactifact.operations")["stringValue"])
    assert [item["name"] for item in operations] == [
        "knowledge.query",
        "HashEmbedder.embed_batch",
    ]

    parent = by_name["retrieval:knowledge.query"]
    assert parent["parentSpanId"] == agent["spanId"]
    op = by_name["embedding:HashEmbedder.embed_batch"]
    assert op["parentSpanId"] == parent["spanId"]
    assert attr(op, "reactifact.operation.depth") == {"intValue": "1"}
    assert attr(op, "gen_ai.operation.name") == {"stringValue": "embeddings"}
    assert json.loads(attr(op, "reactifact.operation.attributes")["stringValue"]) == {
        "texts": 1,
        "dimensions": 8,
    }

    llm = by_name["chat m"]
    assert json.loads(attr(llm, "reactifact.llm.available_tools")["stringValue"]) == [
        "search"
    ]
    assert attr(llm, "reactifact.llm.parse_mode") == {"stringValue": "textual"}
    assert attr(llm, "gen_ai.request.temperature") == {"doubleValue": 0.0}
    assert attr(llm, "gen_ai.request.max_tokens") == {"intValue": "50"}


def test_operation_attributes_redact_nested_dicts_and_lists():
    from types import SimpleNamespace

    from reactifact.redaction import RegexRedactor
    from reactifact.tracing.tracer import RunTracer

    context = SimpleNamespace(
        resources=SimpleNamespace(redactor=RegexRedactor()),
    )
    run_tracer = RunTracer(context, None)  # type: ignore[arg-type]

    cleaned = run_tracer._clean_attributes(
        {
            "filters": {"email": "a@b.com", "kind": "policy"},
            "principals": ["a@b.com"],
        }
    )

    assert cleaned["filters"]["email"] == "[REDACTED:email]"
    assert cleaned["filters"]["kind"] == "policy"
    assert cleaned["principals"] == ["[REDACTED:email]"]


def test_embedder_operations_carry_signature_and_model():
    from reactifact.knowledge import Chunk, ProviderEmbedder
    from reactifact.observe import instrument_embedder
    from reactifact.tracing.tracer import (
        RunTracer,
        reset_current_agent,
        set_current_agent,
    )

    class Provider:
        model = "text-embedding-test"
        signature = "Provider:text-embedding-test@abc123"

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0, 0.0] for _ in texts]

    run_tracer = RunTracer(Context(), Tracer())
    run_tracer.begin_turn(session_id="s")
    token = set_current_agent("rag")
    embedder = instrument_embedder(ProviderEmbedder(Provider(), dimensions=2))
    asyncio.run(embedder.embed(Chunk(text="hello", source_uri="a")))
    reset_current_agent(token)

    from reactifact.events import Event, EventType

    span = run_tracer.record_span(
        Group("rag"),
        Event(EventType.ARTIFACT_CREATED, "Chunk", "a"),
        [],
        1.0,
    )

    assert span is not None
    attributes = span.operations[0].attributes
    assert attributes["provider_signature"] == (
        "Provider:text-embedding-test@abc123:dimensions=2"
    )
    assert attributes["model"] == "text-embedding-test"
