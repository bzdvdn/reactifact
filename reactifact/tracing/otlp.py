"""Generic OTLP/HTTP tracer: exports `RunTrace` as spans with GenAI
semantic-convention attributes (https://opentelemetry.io/docs/specs/semconv/gen-ai/)
to any OTLP/HTTP collector — Jaeger, Tempo, Honeycomb, Datadog Agent, or a
local `otel-collector` — no `opentelemetry-sdk` dependency: built on the same
hand-rolled OTLP/HTTP JSON payload `LangfuseTracer` posts over plain `httpx`
(`reactifact.tracing._otlp`), since that's already all a one-shot,
already-finished-run export needs.

Span tree per run — one `invoke_agent` span per `AgentSpan`, one `chat`
child span per `LLMCall`:

    reactifact run
    └── invoke_agent <agent>
        └── chat <model>

Unlike `LangfuseTracer`, every attribute is vendor-neutral: `gen_ai.*` per
the semantic conventions, plus a `reactifact.*` namespace for the
reads/writes/provenance data specific to reactifact's artifact model — no
`langfuse.*` keys, so any OTLP-consuming backend renders it the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx

from .._httpx import LoopBoundClient
from ..tools import ToolRun
from ._otlp import attr, span_id, trace_id, type_summary, unix_nanos
from .models import AgentSpan, LLMCall, OperationRun, RunTrace
from .tracer import Tracer


class OTLPTracer(Tracer):
    """Observer that exports traces to any OTLP/HTTP collector.

    `endpoint` is the collector's traces path, e.g.
    `http://localhost:4318/v1/traces` for a local `otel-collector`, or your
    vendor's OTLP/HTTP ingestion URL. Pass `headers` for one that requires
    auth (most hosted backends do).
    """

    def __init__(
        self,
        *,
        endpoint: str,
        headers: dict[str, str] | None = None,
        service_name: str = "reactifact",
        client: Any | None = None,
    ):
        self._url = endpoint
        self._service_name = service_name
        self._headers = {"Content-Type": "application/json", **(headers or {})}
        self._http = LoopBoundClient(
            lambda: httpx.AsyncClient(headers=self._headers), client=client
        )

    async def on_turn_end(self, trace: RunTrace) -> None:
        tid = trace_id(trace.id)
        run_start = trace.started_at
        run_end = run_start + timedelta(milliseconds=trace.duration_ms)
        root_span_id = span_id(f"{trace.id}:root")

        spans: list[dict[str, Any]] = [
            {
                "traceId": tid,
                "spanId": root_span_id,
                "name": "reactifact run",
                "kind": 1,  # SPAN_KIND_INTERNAL
                "startTimeUnixNano": unix_nanos(run_start),
                "endTimeUnixNano": unix_nanos(run_end),
                "attributes": [
                    attr("gen_ai.operation.name", "invoke_agent"),
                    attr("reactifact.run.outcome", trace.outcome),
                    attr("reactifact.run.span_count", len(trace.spans)),
                    *(
                        [attr("reactifact.session.id", trace.session_id)]
                        if trace.session_id
                        else []
                    ),
                    *(
                        [
                            attr(
                                "reactifact.human.question",
                                trace.resumed_question_id,
                            )
                        ]
                        if trace.resumed_question_id
                        else []
                    ),
                    *(
                        [
                            attr(
                                "reactifact.human.asked_questions",
                                trace.asked_question_ids,
                            )
                        ]
                        if trace.asked_question_ids
                        else []
                    ),
                    *(
                        [
                            attr(
                                "reactifact.human.resumed_questions",
                                trace.resumed_question_ids,
                            )
                        ]
                        if trace.resumed_question_ids
                        else []
                    ),
                ],
            }
        ]

        for i, span in enumerate(trace.spans):
            spans.append(self._agent_span(tid, root_span_id, run_start, i, span))
            span_start = span.started_at or run_start
            agent_span_id = span_id(f"{tid}:span:{i}:{span.agent}")
            for j, call in enumerate(span.llm_calls):
                spans.append(
                    self._llm_span(
                        tid, agent_span_id, span_start, i, j, span.agent, call
                    )
                )
            for k, tool in enumerate(span.tools):
                spans.append(
                    self._tool_span(
                        tid, agent_span_id, run_start, i, k, span.agent, span, tool
                    )
                )
            for k, op in enumerate(span.operations):
                spans.append(
                    self._operation_span(
                        tid, agent_span_id, run_start, i, k, span.agent, span, op
                    )
                )

        body = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [attr("service.name", self._service_name)]
                    },
                    "scopeSpans": [{"scope": {"name": "reactifact"}, "spans": spans}],
                }
            ]
        }
        await self._http.get().post(self._url, json=body)

    def _agent_span(
        self,
        tid: str,
        parent_span_id: str,
        run_start: datetime,
        index: int,
        span: AgentSpan,
    ) -> dict[str, Any]:
        start = span.started_at or run_start
        end = start + timedelta(milliseconds=span.latency_ms)
        attrs = [
            attr("gen_ai.operation.name", "invoke_agent"),
            attr("gen_ai.agent.name", span.agent),
            attr("reactifact.event_type", span.event_type),
            attr("reactifact.reads", type_summary(span.reads)),
            attr("reactifact.writes", type_summary(span.writes)),
        ]
        if span.event_artifact_type:
            attrs.append(
                attr("reactifact.event_artifact_type", span.event_artifact_type)
            )
        if span.error:
            attrs.append(attr("error.type", span.error))
        if span.produces:
            attrs.append(
                attr(
                    "reactifact.produces",
                    ", ".join(f"{p.name}({p.operations})" for p in span.produces),
                )
            )
        if span.tools:
            attrs.append(
                attr(
                    "reactifact.tools",
                    ", ".join(
                        f"{tool.tool}({tool.latency_ms:.1f}ms"
                        f"{'' if tool.ok else ',failed'})"
                        for tool in span.tools
                    ),
                )
            )
        if span.operations:
            attrs.append(
                attr(
                    "reactifact.operations",
                    [
                        {
                            "kind": op.kind,
                            "name": op.name,
                            "latency_ms": op.latency_ms,
                            "ok": op.ok,
                        }
                        for op in span.operations
                    ],
                )
            )
        return {
            "traceId": tid,
            "spanId": span_id(f"{tid}:span:{index}:{span.agent}"),
            "parentSpanId": parent_span_id,
            "name": f"invoke_agent {span.agent}",
            "kind": 1,
            "startTimeUnixNano": unix_nanos(start),
            "endTimeUnixNano": unix_nanos(end),
            "attributes": attrs,
        }

    def _tool_span(
        self,
        tid: str,
        parent_span_id: str,
        run_start: datetime,
        span_index: int,
        tool_index: int,
        agent: str,
        span: AgentSpan,
        tool: ToolRun,
    ) -> dict[str, Any]:
        start = tool.started_at or span.started_at or run_start
        end = start + timedelta(milliseconds=tool.latency_ms)
        attrs = [
            attr("gen_ai.operation.name", "execute_tool"),
            attr("gen_ai.tool.name", tool.tool),
            attr("gen_ai.agent.name", agent),
            attr("reactifact.tool.ok", tool.ok),
            attr("reactifact.tool.chars", tool.chars),
        ]
        if tool.produce:
            attrs.append(attr("reactifact.tool.produce", tool.produce))
        if tool.args is not None:
            attrs.append(attr("reactifact.tool.arguments", tool.args))
        if tool.output is not None:
            attrs.append(attr("reactifact.tool.output", tool.output))
        if tool.error:
            attrs.append(attr("error.type", tool.error))
        return {
            "traceId": tid,
            "spanId": span_id(f"{tid}:tool:{span_index}:{tool_index}:{tool.tool}"),
            "parentSpanId": parent_span_id,
            "name": f"execute_tool {tool.tool}",
            "kind": 1,
            "startTimeUnixNano": unix_nanos(start),
            "endTimeUnixNano": unix_nanos(end),
            "attributes": attrs,
        }

    def _operation_span(
        self,
        tid: str,
        parent_span_id: str,
        run_start: datetime,
        span_index: int,
        op_index: int,
        agent: str,
        span: AgentSpan,
        op: OperationRun,
    ) -> dict[str, Any]:
        start = op.started_at or span.started_at or run_start
        end = start + timedelta(milliseconds=op.latency_ms)
        op_name = {"embedding": "embeddings"}.get(op.kind, op.kind)
        attrs = [
            attr("gen_ai.operation.name", op_name),
            attr("gen_ai.agent.name", agent),
            attr("reactifact.operation.kind", op.kind),
            attr("reactifact.operation.name", op.name),
            attr("reactifact.operation.ok", op.ok),
            attr("reactifact.operation.depth", op.depth),
        ]
        if op.parent_id:
            attrs.append(attr("reactifact.operation.parent_id", op.parent_id))
        if op.step:
            attrs.append(attr("reactifact.operation.step", op.step))
        if op.attributes:
            attrs.append(attr("reactifact.operation.attributes", op.attributes))
        if op.error:
            attrs.append(attr("error.type", op.error))
        operation_parent = parent_span_id
        if op.parent_id:
            for k, candidate in enumerate(span.operations):
                if candidate.id == op.parent_id:
                    operation_parent = span_id(
                        f"{tid}:operation:{span_index}:{k}:"
                        f"{candidate.kind}:{candidate.name}"
                    )
                    break
        return {
            "traceId": tid,
            "spanId": span_id(
                f"{tid}:operation:{span_index}:{op_index}:{op.kind}:{op.name}"
            ),
            "parentSpanId": operation_parent,
            "name": f"{op.kind}:{op.name}",
            "kind": 1,
            "startTimeUnixNano": unix_nanos(start),
            "endTimeUnixNano": unix_nanos(end),
            "attributes": attrs,
        }

    def _llm_span(
        self,
        tid: str,
        parent_span_id: str,
        span_start: datetime,
        span_index: int,
        call_index: int,
        agent: str,
        call: LLMCall,
    ) -> dict[str, Any]:
        start = call.started_at or span_start
        end = start + timedelta(milliseconds=call.latency_ms)
        attrs = [
            attr("gen_ai.operation.name", "chat"),
            attr("gen_ai.system", call.provider),
            attr("gen_ai.request.model", call.model or call.provider),
            attr("gen_ai.usage.input_tokens", call.prompt_tokens),
            attr("gen_ai.usage.output_tokens", call.completion_tokens),
            attr("gen_ai.agent.name", agent),
        ]
        if call.error:
            attrs.append(attr("error.type", call.error))
        if call.available_tools:
            attrs.append(attr("reactifact.llm.available_tools", call.available_tools))
        if call.tool_calls:
            attrs.append(attr("reactifact.llm.tool_calls", call.tool_calls))
        if call.parse_mode:
            attrs.append(attr("reactifact.llm.parse_mode", call.parse_mode))
        if call.temperature is not None:
            attrs.append(attr("gen_ai.request.temperature", call.temperature))
        if call.max_tokens is not None:
            attrs.append(attr("gen_ai.request.max_tokens", call.max_tokens))
        if call.response_format:
            attrs.append(attr("gen_ai.request.response_format", call.response_format))
        return {
            "traceId": tid,
            "spanId": span_id(f"{tid}:llm:{span_index}:{call_index}:{agent}"),
            "parentSpanId": parent_span_id,
            "name": f"chat {call.model or call.provider}",
            "kind": 1,
            "startTimeUnixNano": unix_nanos(start),
            "endTimeUnixNano": unix_nanos(end),
            "attributes": attrs,
        }
