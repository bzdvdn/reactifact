# chat_mcp — one app, chat + MCP, two trace dashboards

A small FastAPI application that exposes **both** a typed chat flow and an MCP
server from the same process, sharing one `TraceStore` but writing two
independent trace scopes:

| Surface | Entry point | Trace scope | Dashboard |
| --- | --- | --- | --- |
| Chat | `POST /api/chat` (and `/api/chat/stream`) | `chat` | `/dashboards/chat/traces` |
| MCP | `/mcp` (streamable HTTP) | `mcp` | `/dashboards/mcp/traces` |

The chat dashboard has `Question` / `Reply` columns derived from the chat
artifacts; the MCP dashboard uses `mcp_columns()` (`McpToolCall` → `MCP tool`)
from the framework tracing artifact. `dashboard_id=` keeps the browser's
column visibility and saved views separate even though both dashboards share
the same origin and SQLite trace store.

No LLM or API key is needed: both sides search the same tiny in-memory
catalog, and the MCP tools are ordinary `@tool` functions. The MCP server shows
JSON-style `{"error": ...}` classification (`classify_error`) without changing
the MCP response.

## Run

```bash
.venv/bin/python -m examples.chat_mcp.app
# open http://127.0.0.1:8000/
#      http://127.0.0.1:8000/dashboards/chat/traces
#      http://127.0.0.1:8000/dashboards/mcp/traces
```

Send a chat turn:

```bash
curl -s http://127.0.0.1:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message": "tea", "session_id": "demo"}'
```

Call the MCP endpoint with the framework client:

```python
import asyncio

from reactifact.mcp import mcp_http_client


async def main() -> None:
    async with mcp_http_client("http://127.0.0.1:8000/mcp") as client:
        tools = {tool.name: tool for tool in await client.tools()}
        result = await tools["search_catalog"].execute({"query": "tea"})
        print(result.text)


asyncio.run(main())
```

After both calls, the chat run appears only in the chat dashboard and the MCP
calls only in the MCP dashboard, while the shared `traces.db` holds both.

## How it is wired

- **One tracer/store.** `TraceStore(...)` + `Tracer(store=...)` are created once
  in `create_app` and passed to both surfaces.
- **Chat scope.** `Chat` gets `RunConfig(workspace_id="chat", tracer=tracer)`;
  the chat dashboard is `create_trace_router(..., scope="chat",
  columns=[Question, Reply], dashboard_id="chat")`.
- **MCP scope.** `create_mcp_server(..., tracing=MCPTraceConfig(
  context=lambda: MCPTraceContext(scope="mcp", session_id="mcp:demo", ...)))`
  records one standalone `RunTrace` per `tools/call`; the MCP dashboard is
  `create_trace_router(..., scope="mcp", columns=mcp_columns(),
  dashboard_id="mcp")`.
- **MCP lifespan.** `streamable_http_app()` owns a session manager; its
  lifespan is entered from the parent FastAPI lifespan so the MCP endpoint
  starts and stops with the app. The MCP route is appended directly at `/mcp`.
  DNS-rebinding protection is disabled only because this is a localhost demo;
  for a public deployment configure `allowed_hosts` and an auth layer.

Files:

```text
chat_mcp/
├── __init__.py
├── app.py         # FastAPI assembly, lifespan, HTTP routes
├── catalog.py     # deterministic in-memory catalog shared by both sides
├── chat.py        # typed Flow + session-backed Chat scoped to `chat`
├── models.py      # ChatQuestion / ChatReply / ChatTurnRequest
├── tools.py       # MCP @tool functions over the catalog
├── mcp_server.py  # create_mcp_server + streamable-HTTP transport
├── tracing.py     # scopes, MCPTraceConfig, trace columns and two dashboards
└── README.md
```

Tests: `tests/test_chat_mcp_example.py` starts the app, calls both surfaces
over ASGI/streamable HTTP, and checks the scoped dashboards and stored traces.
