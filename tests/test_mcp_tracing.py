"""Server-side MCP tracing over the real in-memory MCP transport."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from reactifact.mcp import (
    MCPRequestInfo,
    McpToolCall,
    MCPTraceConfig,
    MCPTraceContext,
    create_mcp_server,
    mcp_columns,
    mcp_tools,
)
from reactifact.redaction import RegexRedactor
from reactifact.tools import Tool, ToolOutput, tool
from reactifact.tracing import TraceLimits, Tracer, TraceStore

pytest.importorskip("mcp")

from mcp.shared.memory import create_client_server_memory_streams  # noqa: E402

from mcp import ClientSession  # noqa: E402


def run(coro):
    return asyncio.run(coro)


@asynccontextmanager
async def connected(server) -> AsyncGenerator[ClientSession, None]:
    async with create_client_server_memory_streams() as (
        client_streams,
        server_streams,
    ):
        client_read, client_write = client_streams
        server_read, server_write = server_streams

        async def run_server() -> None:
            await server._lowlevel_server.run(
                server_read,
                server_write,
                server._lowlevel_server.create_initialization_options(),
            )

        async with asyncio.TaskGroup() as tg:
            server_task = tg.create_task(run_server())
            async with ClientSession(client_read, client_write) as session:
                await session.initialize()
                yield session
            server_task.cancel()


@tool
async def echo(query: str, token: str = "") -> str:
    """Echoes the query."""
    return f"echo {query}"


@tool
async def sensitive_probe(query: str, token: str = "") -> str:
    """Returns text with PII and a long tail."""
    return f"contact alice@example.com about {query}: {'x' * 300}"


@tool
async def json_failure(query: str) -> str:
    """Returns an application-level error payload."""
    return json.dumps({"error": "plugin not found", "summary": query})


class AlwaysFails(Tool):
    name = "always_fails"
    description = "A tool that returns ToolOutput.error."
    schema = {"type": "object", "properties": {}, "required": []}

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        return ToolOutput(error="deliberately broken")


class Exploding(Tool):
    name = "exploding"
    description = "A tool that raises."
    schema = {"type": "object", "properties": {}, "required": []}

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        raise RuntimeError("boom")


def _classify_json_error(output: ToolOutput) -> str | None:
    if not output.text:
        return None
    try:
        payload = json.loads(output.text)
    except (TypeError, ValueError):
        return None
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])
    return None


def _tracer(tmp_path, *, max_data_chars: int = 1500) -> tuple[Tracer, TraceStore]:
    store = TraceStore(str(tmp_path / "traces.db"))
    tracer = Tracer(store=store, limits=TraceLimits(max_data_chars=max_data_chars))
    return tracer, store


def test_mcp_server_tracing_records_standalone_run_and_per_call_context(tmp_path):
    tracer, store = _tracer(tmp_path)
    state = {"session": "mcp:user-1", "scope": "mcp:test:inner"}
    seen: list[MCPRequestInfo] = []

    def context_for(info: MCPRequestInfo) -> MCPTraceContext:
        seen.append(info)
        return MCPTraceContext(
            scope=state["scope"],
            session_id=state["session"],
            metadata={"app_type": "inner", "environment": "test"},
        )

    config = MCPTraceConfig(
        tracer=tracer,
        context=context_for,
        record_arguments=True,
        record_output=True,
    )
    server = create_mcp_server([echo], tracing=config)

    async def scenario() -> None:
        async with connected(server) as session:
            tools = await mcp_tools(session)
            first = await tools[0].execute({"query": "hello", "token": "secret"})
            assert first.text == "echo hello"
            state["session"] = "mcp:user-2"
            second = await tools[0].execute({"query": "again"})
            assert second.text == "echo again"

    run(scenario())

    assert len(seen) == 2
    assert all(info.tool == "echo" for info in seen)
    assert all(info.request_id for info in seen)
    assert all(info.transport == "jsonrpc" for info in seen)
    assert all(info.protocol_version for info in seen)
    assert all(info.client_name == "mcp" for info in seen)
    assert all(info.client_version == "0.1.0" for info in seen)

    async def verify() -> None:
        first = await store.query(session_id="mcp:user-1", scope="mcp:test:inner")
        second = await store.query(session_id="mcp:user-2", scope="mcp:test:inner")
        assert first["total"] == 1 and second["total"] == 1
        trace = await store.get(first["items"][0]["id"])
        assert trace is not None
        assert trace.outcome == "ok"
        assert trace.metadata["channel"] == "mcp"
        assert trace.metadata["mcp_tool"] == "echo"
        assert trace.metadata["mcp_request_id"]
        assert trace.metadata["mcp_transport"] == "jsonrpc"
        assert trace.metadata["mcp_protocol_version"]
        assert trace.metadata["mcp_client_name"] == "mcp"
        assert trace.metadata["mcp_client_version"] == "0.1.0"
        assert trace.metadata["app_type"] == "inner"
        assert trace.metadata["environment"] == "test"
        span = trace.spans[0]
        assert span.agent == "mcp"
        assert span.stage == "mcp"
        assert span.event_artifact_type == "McpToolCall"
        assert span.tools[0].tool == "echo"
        assert span.tools[0].ok is True
        assert span.tools[0].args == {"query": "hello", "token": "[redacted]"}
        assert span.tools[0].output == "echo hello"
        artifact = McpToolCall.model_validate_json(span.writes[0].data or "{}")
        assert artifact.tool == "echo"
        assert artifact.arguments == {"query": "hello", "token": "[redacted]"}
        assert artifact.result_preview == "echo hello"
        assert artifact.is_error is False
        assert artifact.duration_ms >= 0

    run(verify())


def test_mcp_server_tracing_redacts_and_bounds_artifact_payload(tmp_path):
    tracer, store = _tracer(tmp_path, max_data_chars=600)
    config = MCPTraceConfig(
        tracer=tracer,
        max_data_chars=400,
        record_arguments=True,
        record_output=True,
        redactor=RegexRedactor(),
        sensitive_keys=("token",),
    )
    server = create_mcp_server([sensitive_probe], tracing=config)

    async def scenario() -> None:
        async with connected(server) as session:
            tools = await mcp_tools(session)
            result = await tools[0].execute(
                {"query": "alice@example.com", "token": "super-secret"}
            )
            assert result.error == ""
            assert "alice@example.com" in result.text

    run(scenario())

    async def verify() -> None:
        listed = await store.query()
        assert listed["total"] == 1
        trace = await store.get(listed["items"][0]["id"])
        assert trace is not None
        span = trace.spans[0]
        ref = span.writes[0]
        assert len(ref.data or "") <= 400
        assert "super-secret" not in (ref.data or "")
        assert "alice@example.com" not in (ref.data or "")
        artifact = McpToolCall.model_validate_json(ref.data or "{}")
        assert artifact.arguments["token"] == "[redacted]"
        assert artifact.arguments["query"] != "alice@example.com"
        assert "[REDACTED:email]" in artifact.result_preview
        assert span.tools[0].args == artifact.arguments
        assert span.tools[0].output == artifact.result_preview

    run(verify())


def test_mcp_server_tracing_classifies_json_error_without_changing_result(tmp_path):
    tracer, store = _tracer(tmp_path)
    config = MCPTraceConfig(tracer=tracer, classify_error=_classify_json_error)
    server = create_mcp_server([json_failure], tracing=config)

    async def scenario() -> None:
        async with connected(server) as session:
            tools = await mcp_tools(session)
            result = await tools[0].execute({"query": "missing"})
            assert result.error == ""
            assert json.loads(result.text)["error"] == "plugin not found"

    run(scenario())

    async def verify() -> None:
        listed = await store.query()
        trace = await store.get(listed["items"][0]["id"])
        assert trace is not None
        assert trace.outcome == "error"
        span = trace.spans[0]
        assert span.error == "plugin not found"
        assert span.tools[0].ok is False
        artifact = McpToolCall.model_validate_json(span.writes[0].data or "{}")
        assert artifact.is_error is True
        assert artifact.error == "plugin not found"

    run(verify())


def test_mcp_server_tracing_records_tool_errors_and_exceptions(tmp_path):
    tracer, store = _tracer(tmp_path)
    config = MCPTraceConfig(tracer=tracer)
    server = create_mcp_server([AlwaysFails(), Exploding()], tracing=config)

    async def scenario() -> None:
        async with connected(server) as session:
            tools = {tool.name: tool for tool in await mcp_tools(session)}
            failed = await tools["always_fails"].execute({})
            assert "deliberately broken" in failed.error
            exploded = await tools["exploding"].execute({})
            assert exploded.error != ""

    run(scenario())

    async def verify() -> None:
        listed = await store.query()
        assert listed["total"] == 2
        details = [await store.get(item["id"]) for item in listed["items"]]
        by_tool = {
            trace.spans[0].tools[0].tool: trace
            for trace in details
            if trace is not None
        }
        failed = by_tool["always_fails"]
        assert failed.outcome == "error"
        failed_artifact = McpToolCall.model_validate_json(
            failed.spans[0].writes[0].data or "{}"
        )
        assert failed_artifact.is_error is True
        assert failed_artifact.error == "deliberately broken"
        exploded = by_tool["exploding"]
        assert exploded.outcome == "error"
        exploded_artifact = McpToolCall.model_validate_json(
            exploded.spans[0].writes[0].data or "{}"
        )
        assert exploded_artifact.is_error is True
        assert "RuntimeError: boom" in (exploded_artifact.error or "")
        assert "RuntimeError: boom" in (exploded.spans[0].error or "")

    run(verify())


def test_mcp_server_tracing_can_be_disabled_or_fail_without_failing_tool(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))

    def missing_tracer() -> Tracer | None:
        return None

    def broken_tracer() -> Tracer | None:
        raise RuntimeError("tracer lookup failed")

    disabled = create_mcp_server(
        [echo],
        tracing=MCPTraceConfig(tracer=missing_tracer),
    )
    broken = create_mcp_server(
        [echo],
        tracing=MCPTraceConfig(tracer=broken_tracer),
    )

    async def scenario() -> None:
        for server in (disabled, broken):
            async with connected(server) as session:
                tools = await mcp_tools(session)
                result = await tools[0].execute({"query": "still works"})
                assert result.error == ""
                assert result.text == "echo still works"

    run(scenario())
    assert run(store.query())["total"] == 0


def test_mcp_server_tracing_uses_tracer_background_queue_and_flush(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    tracer = Tracer(store=store, background=True, limits=TraceLimits())
    server = create_mcp_server([echo], tracing=MCPTraceConfig(tracer=tracer))

    async def scenario() -> None:
        async with connected(server) as session:
            tools = await mcp_tools(session)
            result = await tools[0].execute({"query": "queued"})
            assert result.text == "echo queued"
        await tracer.flush()
        assert tracer.background_stats["exported"] == 1
        assert (await store.query())["total"] == 1

    run(scenario())


def test_mcp_columns_exposes_the_typed_artifact_column():
    columns = mcp_columns()
    assert [column.label for column in columns] == ["MCP tool"]
    assert columns[0].field == "tool"
    assert columns[0].agent == "mcp"
    assert columns[0].type is McpToolCall
    assert columns[0].direction == "write"
    assert columns[0].scope == "run"
