"""MCP client: turns tools exposed by an external MCP server into `Tool`s, so
`ToolUse`/`create_tool_agent` call remote MCP tools the same way they
call local ones — no separate code path for "MCP tool" vs. `@tool`. Requires
the `mcp` extra.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from .._extras import require_extra
from ..tools import Tool, ToolOutput


class MCPTool(Tool):
    """One tool from a connected `mcp.ClientSession`, wrapped as a `Tool`.

    `call_name` is the remote tool name when `name` is namespaced with a
    prefix (`mcp_tools(session, prefix="fs.")` -> `fs.read_file` calls
    `read_file` on the server).
    """

    def __init__(
        self,
        session: Any,
        *,
        name: str,
        description: str,
        schema: dict[str, Any],
        destructive: bool = False,
        call_name: str | None = None,
    ):
        self._session = session
        self.name = name
        self._call_name = call_name or name
        self.description = description
        self.schema = schema
        self.destructive = destructive

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        result = await self._session.call_tool(self._call_name, args)
        return _to_tool_output(result)


def _to_tool_output(result: Any) -> ToolOutput:
    texts = [block.text for block in result.content if getattr(block, "text", None)]
    text = "\n".join(texts)
    if result.is_error:
        return ToolOutput(text=text, error=text or "MCP tool call failed")
    data = dict(result.structured_content) if result.structured_content else {}
    return ToolOutput(text=text, data=data)


async def mcp_tools(session: Any, *, prefix: str = "") -> list[Tool]:
    """Lists tools on a connected, initialized `mcp.ClientSession` and wraps each as a `Tool`.

    `prefix` namespaces local tool names (`fs.read_file`) while calls still use
    the remote name on the server.
    """
    listed = await session.list_tools()
    return [
        MCPTool(
            session,
            name=f"{prefix}{t.name}",
            call_name=t.name,
            description=t.description or t.name,
            schema=dict(t.input_schema or {"type": "object", "properties": {}}),
            destructive=bool(t.annotations and t.annotations.destructive_hint),
        )
        for t in listed.tools
    ]


class MCPClient:
    """Long-lived MCP client wrapper: cached/refreshable tools + resources/prompts.

    Use `mcp_stdio_client` / `mcp_http_client` to establish the session and
    yield an `MCPClient`, or construct it around an existing initialized
    `mcp.ClientSession`. `refresh_tools()` re-lists tools after the server's
    tool set changes; `list_resources`/`read_resource` and
    `list_prompts`/`get_prompt` expose the other MCP primitives through one
    object. `attach(session)` swaps in a reconnected session and clears the
    tool cache.
    """

    def __init__(self, session: Any, *, prefix: str = "") -> None:
        self.session = session
        self.prefix = prefix
        self._tools: list[Tool] = []

    async def refresh_tools(self) -> list[Tool]:
        """Re-lists server tools (including a changed schema) and updates the cache."""
        self._tools = await mcp_tools(self.session, prefix=self.prefix)
        return list(self._tools)

    async def tools(self, *, refresh: bool = False) -> list[Tool]:
        """Cached tools; first access fetches, `refresh=True` always re-lists."""
        if refresh or not self._tools:
            return await self.refresh_tools()
        return list(self._tools)

    async def refresh(self) -> list[Tool]:
        """Alias for `refresh_tools()`."""
        return await self.refresh_tools()

    async def attach(self, session: Any, *, refresh: bool = True) -> list[Tool]:
        """Swaps in a freshly connected `ClientSession` after a reconnect.

        Clears the cached tools; with `refresh=True` (default) re-lists them
        from the new session and returns them.
        """
        self.session = session
        self._tools = []
        if not refresh:
            return []
        return await self.refresh_tools()

    async def call_tool(self, name: str, args: Mapping[str, Any] | None = None) -> Any:
        """Calls a remote tool by its server-side name and returns `ToolOutput`."""
        result = await self.session.call_tool(name, dict(args or {}))
        return _to_tool_output(result)

    async def list_resources(self) -> Any:
        return await self.session.list_resources()

    async def list_resource_templates(self) -> Any:
        return await self.session.list_resource_templates()

    async def read_resource(self, uri: str) -> Any:
        return await self.session.read_resource(uri)

    async def list_prompts(self) -> Any:
        return await self.session.list_prompts()

    async def get_prompt(
        self, name: str, arguments: Mapping[str, str] | None = None
    ) -> Any:
        return await self.session.get_prompt(name, dict(arguments or {}))


@asynccontextmanager
async def mcp_stdio_client(
    command: str,
    args: list[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    prefix: str = "",
) -> AsyncGenerator[MCPClient, None]:
    """Spawns an MCP server over stdio and yields an `MCPClient`.

    The connection stays open for the `async with` block; tools/resources
    called after it exits will fail.
    """
    require_extra("mcp_stdio_client", "mcp", "mcp")
    from mcp.client.stdio import StdioServerParameters, stdio_client

    from mcp import ClientSession

    params = StdioServerParameters(command=command, args=args or [], env=env)
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        yield MCPClient(session, prefix=prefix)


@asynccontextmanager
async def mcp_stdio_tools(
    command: str,
    args: list[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    prefix: str = "",
) -> AsyncGenerator[list[Tool], None]:
    """Spawns an MCP server over stdio and yields its tools as `Tool`s.

    Example: `mcp_stdio_tools("npx", ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"])`.
    The connection stays open for the `async with` block; tools called after
    it exits will fail. `prefix=` namespaces tool names.
    """
    async with mcp_stdio_client(command, args, env=env, prefix=prefix) as client:
        yield await client.tools()


@asynccontextmanager
async def mcp_http_client(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    auth: Any = None,
    prefix: str = "",
) -> AsyncGenerator[MCPClient, None]:
    """Connects to an MCP server over streamable HTTP and yields an `MCPClient`."""
    require_extra("mcp_http_client", "mcp", "mcp")
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    from mcp import ClientSession

    async with AsyncExitStack() as stack:
        http_client = None
        if headers is not None or auth is not None:
            http_client = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=headers, auth=auth, timeout=httpx2.Timeout(30.0, read=300.0)
                )
            )
        read, write = await stack.enter_async_context(
            streamable_http_client(url, http_client=http_client)
        )
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        yield MCPClient(session, prefix=prefix)


@asynccontextmanager
async def mcp_http_tools(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    auth: Any = None,
    prefix: str = "",
) -> AsyncGenerator[list[Tool], None]:
    """Connects to an MCP server over streamable HTTP and yields its tools as
    `Tool`s.

    Pass `headers` for servers that require a static credential (e.g.
    `{"Authorization": "Bearer ..."}`), or `auth` (an `httpx2.Auth`) for a
    server that requires OAuth — see `reactifact.mcp.oauth_client_credentials`
    for the machine-to-machine case. The SDK's `streamable_http_client` has
    no `headers=`/`auth=` kwarg of its own; the documented way is a
    pre-configured client, which this builds (and owns/closes) with the same
    recommended timeouts the SDK's own default client uses (30s
    connect/write/pool, 300s read — a server may hold a response stream
    open). Note this must be `httpx2.AsyncClient` (the MCP SDK's own httpx
    fork/dependency, not plain `httpx` — `streamable_http_client` rejects
    the wrong one at the type level), imported lazily here since it's only
    guaranteed installed alongside the `mcp` extra.
    """
    async with mcp_http_client(
        url, headers=headers, auth=auth, prefix=prefix
    ) as client:
        yield await client.tools()


__all__ = [
    "MCPClient",
    "MCPTool",
    "mcp_http_client",
    "mcp_http_tools",
    "mcp_stdio_client",
    "mcp_stdio_tools",
    "mcp_tools",
]
