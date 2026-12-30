"""reactifact.web — FastAPI adapters over chat and pipeline.

The package is the lazy boundary between the runtime and HTTP:

- `create_chat_router` / `create_chat_app` — sessions, history, SSE;
- `create_pipeline_router` / `create_http_app` — typed, stateless runs;
- `create_workspace_app` / `Workspace` — several apps, scoped traces, one mount;
- `ChatRoutes` / `PipelineRoutes` — path overrides;
- `sse` / `SSEEvent` / `sse_stream` / `create_sse_response` — shared transport
  helpers (frame encoding, keep-alive pings, error/done frames);
- `install_error_handlers` / `install_request_id` — app wiring.

FastAPI is imported only when a factory is called, so the core package stays
free of the `web` extra.
"""

from __future__ import annotations

from .chat import create_chat_app, create_chat_router
from .common import (
    DEFAULT_EVENT_NAMES,
    ChatMessage,
    ChatRoutes,
    PipelineRoutes,
    SSEEvent,
    create_sse_response,
    install_error_handlers,
    install_request_id,
    sse,
    sse_stream,
)
from .observability import create_observability_router, mount_observability
from .pipeline import create_http_app, create_pipeline_router
from .workspace import AdminRoutes, Workspace, create_workspace_app

__all__ = [
    "DEFAULT_EVENT_NAMES",
    "AdminRoutes",
    "ChatMessage",
    "ChatRoutes",
    "PipelineRoutes",
    "SSEEvent",
    "Workspace",
    "create_chat_app",
    "create_chat_router",
    "create_http_app",
    "create_observability_router",
    "mount_observability",
    "create_pipeline_router",
    "create_sse_response",
    "create_workspace_app",
    "install_error_handlers",
    "install_request_id",
    "sse",
    "sse_stream",
]
