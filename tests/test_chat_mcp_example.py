"""The chat + MCP example: one app, one store, two scoped trace dashboards."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("mcp")

import httpx2  # noqa: E402
from examples.chat_mcp.app import create_app  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from reactifact.mcp import McpToolCall  # noqa: E402

from mcp import ClientSession  # noqa: E402


def test_chat_and_mcp_share_one_app_store_with_separate_trace_dashboards(tmp_path):
    app = create_app(store_dir=tmp_path)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                base_url="http://127.0.0.1",
            ) as http:
                chat_reply = await http.post(
                    "/api/chat", json={"message": "tea", "session_id": "demo"}
                )
                assert chat_reply.status_code == 200
                assert "tea" in chat_reply.json()["reply"].lower()

                async with (
                    streamable_http_client(
                        "http://127.0.0.1/mcp", http_client=http
                    ) as streams,
                    ClientSession(*streams) as session,
                ):
                    await session.initialize()
                    listed = await session.list_tools()
                    assert {tool.name for tool in listed.tools} == {
                        "search_catalog",
                        "get_catalog_item",
                    }

                    found = await session.call_tool("search_catalog", {"query": "tea"})
                    assert found.is_error is False
                    assert "Green tea" in found.content[0].text

                    missing = await session.call_tool(
                        "get_catalog_item", {"item_id": "missing"}
                    )
                    assert missing.is_error is False
                    assert json.loads(missing.content[0].text)["error"]

                chat_columns = (await http.get("/dashboards/chat/api/columns")).json()[
                    "items"
                ]
                mcp_dash_columns = (
                    await http.get("/dashboards/mcp/api/columns")
                ).json()["items"]
                assert [item["label"] for item in chat_columns] == [
                    "Question",
                    "Reply",
                ]
                assert [item["label"] for item in mcp_dash_columns] == ["MCP tool"]

                chat_runs = (await http.get("/dashboards/chat/api/traces")).json()[
                    "items"
                ]
                assert len(chat_runs) == 1
                assert chat_runs[0]["fields"]["Question"] == "tea"
                assert "tea" in chat_runs[0]["fields"]["Reply"].lower()

                mcp_runs = (await http.get("/dashboards/mcp/api/traces")).json()[
                    "items"
                ]
                assert len(mcp_runs) == 2
                assert {item["fields"]["MCP tool"] for item in mcp_runs} == {
                    "search_catalog",
                    "get_catalog_item",
                }

                chat_page = await http.get("/dashboards/chat/traces")
                mcp_page = await http.get("/dashboards/mcp/traces")
                assert chat_page.status_code == 200
                assert mcp_page.status_code == 200
                assert 'const DASHBOARD_ID="chat";' in chat_page.text
                assert 'const DASHBOARD_ID="mcp";' in mcp_page.text
                assert "/dashboards/chat/api/traces" in chat_page.text
                assert "/dashboards/mcp/api/traces" in mcp_page.text

            chat_store = await app.state.trace_store.query(scope="chat")
            mcp_store = await app.state.trace_store.query(scope="mcp")
            assert chat_store["total"] == 1
            assert mcp_store["total"] == 2

            traces = [
                await app.state.trace_store.get(item["id"])
                for item in mcp_store["items"]
            ]
            by_tool = {
                trace.spans[0].tools[0].tool: trace
                for trace in traces
                if trace is not None
            }
            found_trace = by_tool["search_catalog"]
            assert found_trace.scope == "mcp"
            assert found_trace.session_id == "mcp:demo"
            assert found_trace.metadata["mcp_tool"] == "search_catalog"
            assert found_trace.metadata["mcp_request_id"]
            assert found_trace.metadata["mcp_transport"] == "streamable-http"
            assert found_trace.metadata["mcp_protocol_version"]
            artifact = McpToolCall.model_validate_json(
                found_trace.spans[0].writes[0].data or "{}"
            )
            assert artifact.tool == "search_catalog"
            assert artifact.arguments == {"query": "tea"}
            assert artifact.is_error is False

            missing_trace = by_tool["get_catalog_item"]
            assert missing_trace.outcome == "error"
            missing_artifact = McpToolCall.model_validate_json(
                missing_trace.spans[0].writes[0].data or "{}"
            )
            assert missing_artifact.is_error is True
            assert "unknown item: missing" in (missing_artifact.error or "")

    asyncio.run(scenario())
