# MCP

reactifact speaks [MCP](https://modelcontextprotocol.io) both ways: call tools
from an external MCP server as ordinary `Tool`s, or expose reactifact's own
`Tool`s (and a running `Context`) as an MCP server for Claude Desktop, Claude
Code, or another agent to call into. Both require the `mcp` extra:

```bash
pip install "reactifact[mcp]"
```

Nothing in reactifact's core imports `mcp` — a bare `pip install reactifact`
never pulls in the SDK; `reactifact.mcp` raises a readable `ImportError` with
the install hint if you use it without the extra.

## Client: call remote MCP tools

`mcp_stdio_tools`/`mcp_http_tools` connect to an MCP server and yield its
tools as a `list[Tool]` — the same `Tool` contract `create_tool_agent` / `ToolLoop` already
take, so a remote MCP tool and a local `@tool` function are interchangeable:

```python
# not-run: illustrative
from reactifact import Flow
from reactifact.mcp import mcp_stdio_tools
from reactifact.recipes import create_tool_agent
from reactifact.tools.use import ToolAnswer

async with mcp_stdio_tools(
    "npx", ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
) as tools:
    flow = Flow("fs")
    question = flow.input(Question)
    answer = create_tool_agent(
        flow,
        name="fs",
        source=question,
        output=ToolAnswer,
        system="Answer questions about files in /tmp.",
        tools=tools,
    )
    flow.output(answer)
```

`mcp_http_tools(url, headers=...)` connects over streamable HTTP the same
way — pass `headers` for a server that requires a static credential (e.g.
`{"Authorization": "Bearer ..."}`). Both are thin wrappers over
`mcp.ClientSession` — use `mcp_tools(session)` directly if you're managing
the session yourself (a custom transport, …).

### Persistent client: refresh, resources, prompts

For a long-lived server, or when you need resources/prompts in addition to
tools, use `mcp_stdio_client` / `mcp_http_client` (same arguments). They yield
an `MCPClient` around the initialized session:

```python
# not-run: illustrative
from reactifact.mcp import mcp_stdio_client

async with mcp_stdio_client(
    "npx",
    ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
    prefix="fs.",
) as client:
    tools = await client.tools()            # cached; first access calls list_tools
    assert tools[0].name.startswith("fs.")
    out = await tools[0].execute({...})     # calls the remote (unprefixed) name

    tools = await client.refresh_tools()    # re-list after the server tool set changes
    direct = await client.call_tool("read_file", {"path": "/tmp/a"})  # server-side name

    resources = await client.list_resources()
    templates = await client.list_resource_templates()
    body = await client.read_resource("context://artifact/<id>")
    prompts = await client.list_prompts()
    prompt = await client.get_prompt("summarize", {"topic": "release"})

    # after a transport reconnect:
    tools = await client.attach(new_session)  # clears cache and re-lists
```

`prefix=` namespaces local `Tool` names (`fs.read_file`) while execution still
uses the remote name; this avoids collisions when several MCP servers are
combined in one `tools=` list. `attach(session, refresh=False)` swaps the
session without listing; the next `tools()` call fetches lazily. Resource and
prompt methods return the MCP SDK result objects directly. `MCPTool` exposes
`call_name` when you need the server-side name of a namespaced tool.

### OAuth (client_credentials)

For a server that requires OAuth rather than a static header,
`oauth_client_credentials` builds an `auth=` value for `mcp_http_tools` using
the `client_credentials` grant — machine-to-machine, no browser or human
consent involved:

```python
from reactifact.mcp import mcp_http_tools, oauth_client_credentials

auth = oauth_client_credentials(
    "https://mcp.example.com",
    client_id="...",
    client_secret="...",
    issuer="https://auth.example.com",  # the authorization server that issued them
)
async with mcp_http_tools("https://mcp.example.com", auth=auth) as tools:
    ...
```

`issuer` pins the token exchange to that specific authorization server's
discovered metadata, so a compromised or misconfigured MCP server can't
redirect the credential exchange elsewhere. Tokens are cached in memory for
the life of the `auth` object (`InMemoryTokenStorage`); pass your own
`storage=` to persist them across restarts.

This covers `client_credentials` only — the flow where the agent itself
holds the credential. The authorization-code flow (a person granting consent
through a browser redirect) needs a `redirect_handler`/`callback_handler`
wired to whatever hosts the app, which is host-specific plumbing outside
this library's scope; use `mcp.client.auth.OAuthClientProvider` directly
for that.

## Server: expose reactifact as MCP

`create_mcp_server` builds an `mcp.server.mcpserver.MCPServer` from a list of
`Tool`s — hand-written `Tool` subclasses and `@tool`-decorated functions alike,
since both already carry a JSON schema (`Tool.schema`) that becomes the MCP
tool's real argument names and types, not one opaque `**kwargs`:

```python
from reactifact.mcp import create_mcp_server
from reactifact.tools import tool

@tool
async def search_catalog(query: str, limit: int = 10) -> str:
    """Searches the product catalog."""
    ...

server = create_mcp_server([search_catalog], name="my-app")
await server.run_stdio_async()
```

A typed `Application` is a tool as well — the MCP argument schema comes
from the flow's `seed_type`, and the result is the latest `answer_type`:

```python
# flow is a Flow with typed input/output endpoints
app = flow.compile()
server = create_mcp_server(
    [app.as_tool(name="ask_knowledge", description="Ask the KB flow")],
    name="my-app",
)
```

`destructive=True` on a `Tool` becomes the MCP tool's `destructiveHint`
annotation — the same signal Claude Desktop's own confirmation UI reads.

### Exposing a Context

Pass `context=` to also publish two read-only resources over MCP — an
external client can inspect a running reactifact app's state, including
provenance, the same way your own code does with `context.list_artifacts()`/
`context.get()`:

```python
server = create_mcp_server(tools, context=ctx, name="my-app")
```

- `context://artifacts/{artifact_type}` — every artifact of one type, newest
  first (e.g. `context://artifacts/Answer`).
- `context://artifact/{artifact_id}` — one artifact's current data and
  version.

### Mounting over HTTP

`server.streamable_http_app()` returns a Starlette app — mount it on the same
FastAPI app as `create_trace_router`/`create_chat_router`:

```python
app.mount("/mcp", server.streamable_http_app())
```

### Tracing server calls

`create_mcp_server(..., tracing=MCPTraceConfig(...))` records every
`tools/call` as a standalone `RunTrace` — no `Runtime` or `Context` is needed.
Each call becomes one `AgentSpan` (`agent="mcp"`, `stage="mcp"`) with a
`ToolRun` and a typed `McpToolCall` write artifact (`tool`, `arguments`,
`result_preview`, `is_error`, `error`, `duration_ms`). A stateless HTTP MCP
server therefore uses the same trace store, filters, tags and dashboard as chat
turns, with its own scope (for example `mcp:<environment>:<app_type>`).

```python
from reactifact.mcp import (
    MCPTraceConfig,
    MCPTraceContext,
    create_mcp_server,
    mcp_columns,
)

tracing = MCPTraceConfig(
    tracer=lambda: app.state.mcp_tracer,  # Tracer/CompositeTracer or provider; None = off
    context=lambda: MCPTraceContext(
        scope=f"mcp:{environment}:{app_type}",
        session_id=f"mcp:{uid or 'local'}",
        metadata={"app_type": app_type, "environment": environment},
    ),
    record_arguments=True,
    record_output=True,
    redactor=...,
    classify_error=classify_json_error,
)
server = create_mcp_server(tools, name="my-app", tracing=tracing)
```

- `context` is resolved on every call, so request-scoped principal/session data
  (including values read from a `ContextVar`) is captured per call. The callback
  may accept an `MCPRequestInfo` argument (`tool`, `request_id`, `transport`,
  `protocol_version`, `client_name`, `client_version`, `session_id`) or take no
  arguments. The framework adds `channel="mcp"` and the non-empty request fields
  as `mcp_tool`, `mcp_request_id`, `mcp_transport`, `mcp_protocol_version`,
  `mcp_client_name`, `mcp_client_version` and `mcp_session_id` on
  `RunTrace.metadata`.
- `record_arguments` is off by default; `record_output` is on. Recorded
  arguments mask sensitive keys by default (`token`, `secret`, `password`,
  `authorization`, `cookie`, `api_key`, `apikey`; pass `sensitive_keys=()` to
  disable) and both arguments and output pass through `redactor` and the
  `max_data_chars`/`Tracer.limits.max_data_chars` bound.
- `classify_error` receives the `ToolOutput` and can return an error string for
  an application-level error payload (for example JSON `{"error": ...}`).
  It marks the trace `is_error`/`error` without changing the MCP response;
  `ToolOutput.error` and raised exceptions are always recorded.
- `mcp_columns()` returns the default `TraceColumn` for the typed
  `McpToolCall` artifact (`tool`, `arguments`, `result_preview`, `is_error`,
  `error`, `duration_ms`). Applications can use the generic model directly or
  add their own `TraceColumn` filters for the same `McpToolCall` write payload.
  For a dedicated MCP dashboard, combine it with `dashboard_id=` as described
  in [Observability](observability.md).
- The bridge instruments the tool call itself, so the same tracing works for
  stdio, streamable HTTP and in-memory MCP transports. Export uses the existing
  `Tracer`: `TraceLimits`, sampling/`background=True` queueing and
  `flush()`/`aclose()` behave exactly as for runtime turns.

Tracing is observational: a tracer provider/sink failure is logged and never
fails the tool call, and no `Context` is mutated. See
[`examples/chat_mcp`](https://github.com/bzdvdn/reactifact/tree/master/examples/chat_mcp) for a complete FastAPI app
with chat and MCP in one process and separate scoped trace dashboards.

## Security model: no built-in authorization

reactifact's authorization is opt-in on `RuntimeResources` (`Principal`,
`PermissionPolicy`, `Access`; see [Trust & safety](safety.md)). The MCP bridge
itself adds no per-resource or per-tool authorization. Concretely, for
`create_mcp_server`:

- The two `context=` resources (`context://artifacts/...`, `context://artifact/...`)
  are **read-only** — an MCP client can inspect any artifact in the `Context`
  you pass, with no per-artifact-type or per-field redaction.
- **Tools are not sandboxed by MCP exposure.** Any `Tool` you hand to
  `create_mcp_server` is just as callable — and just as capable of mutating
  state — as it would be inside your own `create_tool_agent` / `ToolLoop` loop. If a tool
  can write to a database or call a paid API, an MCP client that can call it
  can do the same, exactly like a local tool-calling agent — MCP is a
  transport, not a permission boundary.

The host application owns access control: only pass a `Context` you're
willing to expose read-only in full, and only pass `Tool`s you're willing to
let any connected MCP client invoke. Gate destructive tools the same way you
would for a local `create_tool_agent(..., hitl=True)` (§60) if a human approval step
is needed before a mutating tool actually runs.

## Errors: `ToolOutput.error` → MCP `is_error`

A `Tool` that returns `ToolOutput(error=...)` (or raises) surfaces to the MCP
caller as `is_error=True` with your message intact — reactifact raises the
SDK's own `ToolError` internally for this, the one exception type the SDK
does not mask down to a generic "Error executing tool …" for the caller.
