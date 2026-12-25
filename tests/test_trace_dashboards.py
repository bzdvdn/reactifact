"""Multiple trace dashboards can share one store and app."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from reactifact.mcp import McpToolCall, mcp_columns
from reactifact.tracing import AgentSpan, ArtifactRef, RunTrace, TraceColumn, TraceStore
from reactifact.tracing.web import create_trace_router


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _seed(store: TraceStore, trace: RunTrace) -> None:
    _run(store.export(trace))


def _ref(artifact_id: str, data_type: str, data: dict[str, Any]) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=artifact_id,
        version=1,
        op_type="create",
        data_type=data_type,
        data=json.dumps(data),
    )


def test_chat_and_mcp_dashboards_share_store_with_distinct_columns(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    started = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        store,
        RunTrace(
            id="chat-run",
            session_id="chat-session",
            scope="test:inner",
            started_at=started,
            outcome="completed",
            spans=[
                AgentSpan(
                    agent="user_context",
                    reads=[],
                    writes=[_ref("q1", "Question", {"text": "Why is the sky blue?"})],
                )
            ],
        ),
    )
    _seed(
        store,
        RunTrace(
            id="mcp-run",
            session_id="mcp:user-1",
            scope="mcp:test:inner",
            started_at=started,
            outcome="ok",
            spans=[
                AgentSpan(
                    agent="mcp",
                    writes=[
                        _ref(
                            "mcp-tool:1",
                            "McpToolCall",
                            McpToolCall(tool="search_knowledge").model_dump(),
                        )
                    ],
                )
            ],
        ),
    )

    app = FastAPI()
    app.include_router(
        create_trace_router(
            store,
            scope="test:inner",
            columns=[
                TraceColumn(
                    label="Question",
                    field="text",
                    agent="user_context",
                    type="Question",
                    direction="write",
                    scope="run",
                )
            ],
            dashboard_id="chat",
        ),
        prefix="/dashboards/chat",
    )
    app.include_router(
        create_trace_router(
            store,
            scope="mcp:test:inner",
            columns=mcp_columns(),
            dashboard_id="mcp",
        ),
        prefix="/dashboards/mcp",
    )
    client = TestClient(app)

    chat_columns = client.get("/dashboards/chat/api/columns").json()["items"]
    mcp_columns_payload = client.get("/dashboards/mcp/api/columns").json()["items"]
    assert [item["label"] for item in chat_columns] == ["Question"]
    assert [item["label"] for item in mcp_columns_payload] == ["MCP tool"]

    chat = client.get("/dashboards/chat/api/traces").json()
    mcp = client.get("/dashboards/mcp/api/traces").json()
    assert [item["id"] for item in chat["items"]] == ["chat-run"]
    assert chat["items"][0]["fields"]["Question"] == "Why is the sky blue?"
    assert [item["id"] for item in mcp["items"]] == ["mcp-run"]
    assert mcp["items"][0]["fields"]["MCP tool"] == "search_knowledge"

    chat_page = client.get("/dashboards/chat/traces")
    mcp_page = client.get("/dashboards/mcp/traces")
    assert chat_page.status_code == 200 and mcp_page.status_code == 200
    assert 'const DASHBOARD_ID="chat";' in chat_page.text
    assert 'const DASHBOARD_ID="mcp";' in mcp_page.text
    assert "/dashboards/chat/api/traces" in chat_page.text
    assert "/dashboards/mcp/api/traces" in mcp_page.text
    assert "reactifact-columns:'+DASHBOARD_ID" in chat_page.text
    assert "reactifact-views:'+DASHBOARD_ID" in mcp_page.text


def test_trace_dashboard_without_dashboard_id_keeps_legacy_storage_keys(tmp_path):
    store = TraceStore(str(tmp_path / "traces.db"))
    app = FastAPI()
    app.include_router(create_trace_router(store))
    page = TestClient(app).get("/traces")
    assert page.status_code == 200
    assert 'const DASHBOARD_ID="";' in page.text
    assert (
        "const VIEWS_KEY=DASHBOARD_ID?'reactifact-views:'+DASHBOARD_ID:'reactifact-views';"
        in (page.text)
    )
