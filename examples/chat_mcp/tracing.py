"""Trace wiring for the example: scopes, MCP policy and two dashboards."""

from __future__ import annotations

import json

from fastapi import FastAPI
from reactifact.mcp import MCPTraceConfig, MCPTraceContext, mcp_columns
from reactifact.redaction import RegexRedactor
from reactifact.tools import ToolOutput
from reactifact.tracing import TraceColumn, Tracer, TraceStore
from reactifact.tracing.web import create_trace_router

from .models import ChatQuestion, ChatReply

#: Two trace scopes sharing one store: chat runs and standalone MCP runs.
CHAT_SCOPE = "chat"
MCP_SCOPE = "mcp"


def classify_mcp_error(output: ToolOutput) -> str | None:
    """Marks a JSON `{"error": ...}` payload as a trace error only."""
    if not output.text:
        return None
    try:
        payload = json.loads(output.text)
    except (TypeError, ValueError):
        return None
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])
    return None


def chat_trace_columns() -> list[TraceColumn]:
    return [
        TraceColumn(
            label="Question",
            field="text",
            agent="answer-chat",
            type=ChatQuestion,
            direction="read",
            scope="run",
        ),
        TraceColumn(
            label="Reply",
            field="text",
            agent="answer-chat",
            type=ChatReply,
            direction="write",
            scope="run",
        ),
    ]


def mcp_trace_config(tracer: Tracer) -> MCPTraceConfig:
    return MCPTraceConfig(
        tracer=tracer,
        context=lambda: MCPTraceContext(
            scope=MCP_SCOPE,
            session_id="mcp:demo",
            metadata={"surface": "mcp"},
        ),
        record_arguments=True,
        record_output=True,
        redactor=RegexRedactor(),
        max_data_chars=2_000,
        classify_error=classify_mcp_error,
    )


def mount_trace_dashboards(app: FastAPI, trace_store: TraceStore) -> None:
    """Mounts separate dashboards over the same store, one per scope."""
    app.include_router(
        create_trace_router(
            trace_store,
            scope=CHAT_SCOPE,
            columns=chat_trace_columns(),
            dashboard_id="chat",
        ),
        prefix="/dashboards/chat",
    )
    app.include_router(
        create_trace_router(
            trace_store,
            scope=MCP_SCOPE,
            columns=mcp_columns(),
            dashboard_id="mcp",
        ),
        prefix="/dashboards/mcp",
    )
