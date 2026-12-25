"""MCP server assembly for the example."""

from __future__ import annotations

from typing import Any

from mcp.server.transport_security import TransportSecuritySettings
from reactifact.mcp import create_mcp_server
from reactifact.tracing import Tracer

from .tools import get_catalog_item, search_catalog
from .tracing import mcp_trace_config


def build_mcp_server(tracer: Tracer) -> Any:
    """Builds the MCP server; every tool call is traced into the shared store."""
    return create_mcp_server(
        [search_catalog, get_catalog_item],
        name="chat-mcp-demo",
        tracing=mcp_trace_config(tracer),
    )


def build_mcp_http_app(server: Any) -> Any:
    """Streamable-HTTP transport for the example's `/mcp` endpoint."""
    return server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        # Local demo; for a public deployment configure allowed_hosts/origins
        # (or an auth/proxy layer) instead of disabling DNS-rebinding checks.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
