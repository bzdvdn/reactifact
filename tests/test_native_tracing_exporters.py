"""Native tracing exporters, trace models, and trace diff coverage."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from reactifact.decisions import Decision
from reactifact.tools import ToolRun
from reactifact.tracing import (
    AgentSpan,
    ArtifactRef,
    LLMCall,
    OperationRun,
    RelationRef,
    RunTrace,
    StepRun,
    diff_traces,
)
from reactifact.tracing._otlp import (
    attr,
    span_id,
    trace_id,
    type_summary,
    unix_nanos,
)
from reactifact.tracing.langfuse import LangfuseTracer
from reactifact.tracing.otlp import OTLPTracer


class FakeHTTP:
    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    async def post(self, url: str, json: dict[str, Any]) -> Any:
        self.posts.append((url, json))
        return {"ok": True}

    async def aclose(self) -> None:
        self.closed = True


def _rich_trace() -> RunTrace:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    span = AgentSpan(
        agent="agent-a",
        event_type="created",
        event_artifact_type="Question",
        event_artifact_id="a1",
        error="boom",
        latency_ms=12.0,
        started_at=start,
        reads=[ArtifactRef(artifact_id="a1", data_type="Question", data='{"q": 1}')],
        writes=[ArtifactRef(artifact_id="a2", data_type="Answer", data='{"a": 2}')],
        relations=[RelationRef(source_id="a1", relation="to", target_id="a2")],
        produces=[
            StepRun(name="produce-a", operations=2, latency_ms=3.0, started_at=start),
            StepRun(name="produce-b", operations=1, latency_ms=2.0),
        ],
        tools=[
            ToolRun(
                tool="lookup",
                latency_ms=4.0,
                ok=False,
                chars=7,
                produce="produce-a",
                args={"x": 1},
                output="result",
                error="tool-fail",
                started_at=start,
            ),
            ToolRun(tool="quiet", latency_ms=1.0, ok=True, chars=0),
        ],
        operations=[
            OperationRun(
                id="op1",
                agent="agent-a",
                step="s1",
                kind="embedding",
                name="embed",
                latency_ms=2.0,
                started_at=start,
            ),
            OperationRun(
                id="op2",
                parent_id="op1",
                step="s1",
                kind="index",
                name="upsert",
                latency_ms=1.0,
                ok=False,
                error="index-fail",
                depth=1,
                attributes={"count": 3},
            ),
        ],
        llm_calls=[
            LLMCall(
                agent="agent-a",
                step="s1",
                provider="provider-a",
                model="model-a",
                messages=[{"role": "user", "content": "hi"}],
                response="hello",
                available_tools=["lookup"],
                tool_calls=[{"id": "call-1"}],
                parse_mode="native",
                temperature=0.2,
                max_tokens=256,
                response_format={"type": "json_object"},
                prompt_tokens=3,
                completion_tokens=4,
                latency_ms=5.0,
                started_at=start,
                error="llm-error",
            ),
            LLMCall(provider="provider-b", prompt_tokens=1, completion_tokens=2),
        ],
    )
    second = AgentSpan(
        agent="agent-b",
        latency_ms=1.0,
        reads=[],
        writes=[ArtifactRef(artifact_id="a3", data_type="Report")],
    )
    return RunTrace(
        id="run-123456789",
        session_id="session-1",
        scope="workspace-1",
        parent_run_id="parent-1",
        branch="main",
        metadata={"user": "bob"},
        invocation_id="inv-1",
        invocation_scope="scope-1",
        idempotency_key="idem-1",
        started_at=start,
        duration_ms=20.0,
        outcome="completed",
        spans=[span, second],
        decisions=[
            Decision(
                code="skipped_guard",
                agent="agent-a",
                step="s1",
                reason="not ready",
                detail={"x": "1"},
                event_type="updated",
                event_artifact_type="Question",
                event_artifact_id="abc123456789",
            )
        ],
    )


def test_langfuse_and_otlp_exporters_build_full_rich_payloads() -> None:
    trace = _rich_trace()
    lf_http = FakeHTTP()
    lf = LangfuseTracer(
        public_key="pub", secret_key="sec", host="https://lf.example/", client=lf_http
    )
    otlp_http = FakeHTTP()
    otlp = OTLPTracer(
        endpoint="https://collector/v1/traces",
        headers={"x-token": "t"},
        service_name="svc",
        client=otlp_http,
    )
    asyncio.run(lf.on_turn_end(trace))
    asyncio.run(otlp.on_turn_end(trace))
    assert lf_http.posts[0][0] == "https://lf.example/api/public/otel/v1/traces"
    lf_spans = lf_http.posts[0][1]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(lf_spans) >= 10
    names = {span["name"] for span in lf_spans}
    assert {
        "reactifact run",
        "agent-a",
        "produce-a",
        "lookup",
        "embedding:embed",
        "index:upsert",
        "llm:model-a",
    } <= names
    attrs = {a["key"]: a["value"] for a in lf_spans[1]["attributes"]}
    assert attrs["langfuse.session.id"]["stringValue"] == "session-1"
    assert attrs["langfuse.observation.metadata.error"]["stringValue"] == "boom"
    assert attrs["langfuse.observation.metadata.produces"]["stringValue"]
    assert attrs["langfuse.observation.metadata.tools"]["stringValue"]
    assert attrs["langfuse.observation.metadata.operations"]["stringValue"]

    assert otlp_http.posts[0][0] == "https://collector/v1/traces"
    otlp_spans = otlp_http.posts[0][1]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    otlp_names = {span["name"] for span in otlp_spans}
    assert {
        "reactifact run",
        "invoke_agent agent-a",
        "execute_tool lookup",
        "execute_tool quiet",
        "embedding:embed",
        "index:upsert",
        "chat model-a",
    } <= otlp_names
    op_span = next(s for s in otlp_spans if s["name"] == "index:upsert")
    assert op_span["parentSpanId"] != otlp_spans[0]["spanId"]
    attrs_o = {a["key"]: a["value"] for a in otlp_spans[1]["attributes"]}
    assert attrs_o["reactifact.produces"]["stringValue"]
    assert attrs_o["reactifact.tools"]["stringValue"]
    assert attrs_o["reactifact.operations"]["stringValue"]


def test_langfuse_and_otlp_minimal_trace_and_close() -> None:
    trace = RunTrace(id="minimal", outcome="completed", duration_ms=1.0)
    for tracer in (
        LangfuseTracer(public_key="p", secret_key="s", client=FakeHTTP()),
        OTLPTracer(endpoint="http://otlp", client=FakeHTTP()),
    ):
        asyncio.run(tracer.on_turn_end(trace))
        asyncio.run(tracer._http.aclose())
    # Loop-bound clients close cleanly
    lf = LangfuseTracer(public_key="p", secret_key="s", host="http://localhost")
    asyncio.run(lf._http.aclose())
    assert lf._http.raw() is None


def test_trace_models_reports_decisions_and_helpers() -> None:
    trace = _rich_trace()
    assert len(trace.llm_calls) == 2
    assert len(trace.operations) == 2
    trace.add_span(AgentSpan(agent="agent-c"))
    assert trace.spans[-1].agent == "agent-c"
    assert trace.why("guard")
    assert trace.why("x 1")
    assert trace.why("zzz-not-found") == []
    assert trace.why() == trace.decisions
    why_text = trace.why_text("guard")
    assert "skipped_guard" in why_text and "event=updated" in why_text
    assert "invocation=inv-1" in why_text
    assert "reason=not ready" in why_text
    missing = RunTrace(id="empty").why_text("nothing")
    assert "no decisions" in missing and "nothing" in missing
    assert RunTrace(id="empty").why_text().endswith("empty")
    for rendered in (
        trace.to_text(),
        trace.to_markdown(),
        trace.to_html(),
        trace.to_dict(),
    ):
        assert rendered
    text = trace.to_text()
    assert "span agent-a" in text and "step produce-a" in text and "llm" in text
    assert "write Answer a2" in text and "decisions" in text
    md = trace.to_markdown()
    assert "### Spans" in md and "### Decisions" in md and "write `Answer`" in md
    empty_md = RunTrace(id="e").to_markdown()
    assert "_No spans._" in empty_md
    html = trace.to_html()
    assert "<details open>" in html and "skipped_guard" in html
    empty_html = RunTrace(id="e").to_html()
    assert "No decisions recorded" in empty_html
    nd = RunTrace(
        id="nd",
        decisions=[Decision(code="fallback", detail={})],
    )
    assert "fallback" in nd.to_text()
    assert "fallback" in nd.to_markdown()
    assert "fallback" in nd.to_html()
    dec = Decision(
        code="c",
        event_artifact_type="T",
        reason="",
        detail={},
    )
    assert "event=T" in RunTrace(id="d", decisions=[dec]).why_text()


def test_trace_diff_and_otlp_helpers() -> None:
    left = _rich_trace()
    right = RunTrace(
        id="run-second",
        outcome="failed",
        duration_ms=5.0,
        spans=[
            AgentSpan(
                agent="agent-b",
                writes=[ArtifactRef(artifact_id="new", data_type="New")],
            )
        ],
    )
    diff = diff_traces(left, right)
    assert diff.token_delta == -(3 + 4 + 1 + 2)
    text = diff.to_text()
    assert (
        "outcome" in text and "spans - agent-a" in text and "steps - produce-a" in text
    )
    assert "writes + New new" in text
    assert "writes - Answer a2" in text
    assert "```text" in diff.to_markdown()
    assert diff.to_dict()["left"] == left.id
    # equal traces produce no added/removed lines
    assert "spans + " not in diff_traces(right, right).to_text()

    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert unix_nanos(now).isdigit()
    assert len(trace_id("x")) == 32 and len(span_id("x")) == 16
    assert attr("b", True)["value"] == {"boolValue": True}
    assert attr("i", 1)["value"] == {"intValue": "1"}
    assert attr("f", 1.5)["value"] == {"doubleValue": 1.5}
    assert attr("n", None)["value"] == {"stringValue": ""}
    assert attr("s", "x")["value"] == {"stringValue": "x"}
    assert attr("d", {"a": 1})["value"]["stringValue"] == '{"a": 1}'
    assert type_summary([ArtifactRef(artifact_id="a", data_type="T"), "raw"]) == {
        "T": 1,
        "str": 1,
    }


def test_provenance_graph_hides_deletion_audit_markers_by_default() -> None:
    from reactifact.viz import trace_provenance_graph, trace_provenance_to_mermaid

    trace = RunTrace(
        id="deletion-graph",
        spans=[
            AgentSpan(
                agent="cleanup",
                writes=[
                    ArtifactRef(
                        artifact_id="deleted:scratch:1",
                        op_type="create",
                        data_type="Deletion",
                    ),
                    ArtifactRef(
                        artifact_id="scratch",
                        op_type="delete",
                        data_type="Scratch",
                    ),
                    ArtifactRef(
                        artifact_id="answer",
                        op_type="create",
                        data_type="Answer",
                    ),
                ],
                relations=[
                    RelationRef(
                        source_id="deleted:scratch:1",
                        relation="derived_from",
                        target_id="answer",
                        source_type="Deletion",
                        target_type="Answer",
                    )
                ],
            )
        ],
    )
    source, truncated = trace_provenance_graph(trace, clickable=True)
    assert not truncated
    assert "Deletion" not in source
    assert "scratch" in source and "deleted Scratch" in source
    assert "Answer" in source and "derived_from" not in source
    assert "classDef deleted" in source
    with_markers = trace_provenance_to_mermaid(trace, include_internal=True)
    assert "Deletion" in with_markers and "derived_from" in with_markers
