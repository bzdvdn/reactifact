"""Compose several `Application`s into one FastAPI app under URL prefixes.

One `Application` is one workspace: it owns a pipeline, a chat (optional) and a
trace scope. `create_workspace_app` mounts each workspace under its prefix and
points every trace dashboard at the same shared `TraceStore` (SQLite) or
`PostgresStore`, filtered by the workspace's `workspace_id`.

This is transport composition, not a runtime primitive: a `Workspace` holds no
`Context`, scheduler or lifecycle of its own. It is a convenient place to keep
the prefix, chat, route overrides and auth dependencies together.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ..application import Application
from ..chat import Chat
from .chat import create_chat_router
from .common import (
    ChatRoutes,
    PipelineRoutes,
    install_error_handlers,
    install_request_id,
)
from .pipeline import create_pipeline_router

if TYPE_CHECKING:
    from ..tracing.store import TraceStoreProtocol

RequestFactory = Callable[[Any], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]


def _normalize_prefix(prefix: str) -> str:
    value = "/" + prefix.strip("/")
    return "" if value == "/" else value


def _prefix_scope(prefix: str) -> str:
    return prefix.strip("/").replace("/", ":") or "root"


@dataclass
class Workspace:
    """One domain mounted under `prefix` inside a shared FastAPI app."""

    prefix: str
    app: Application
    chat: Chat | None = None
    #: Stable trace scope. Defaults to the app's `workspace_id`, then to the
    #: URL prefix. Set it explicitly when the URL may change.
    workspace_id: str | None = None
    routes: PipelineRoutes | Mapping[str, str | None] | None = None
    chat_routes: ChatRoutes | Mapping[str, Any] | None = None
    dependencies: Sequence[Any] = field(default_factory=tuple)
    request_factory: RequestFactory | None = None
    chat_request_factory: RequestFactory | None = None
    contracts: bool = True

    @property
    def mount(self) -> str:
        return _normalize_prefix(self.prefix)

    @property
    def effective_workspace_id(self) -> str:
        return self.workspace_id or self.app.workspace_id or _prefix_scope(self.mount)


@dataclass
class AdminRoutes:
    """Optional unscoped trace dashboard (all workspaces) behind auth."""

    prefix: str = "/admin"
    dependencies: Sequence[Any] = field(default_factory=tuple)
    username: str | None = None
    password: str | None = None


def _close(sink: Any) -> None:
    close = getattr(sink, "close", None)
    if callable(close):
        close()


def create_workspace_app(
    workspaces: Sequence[Workspace],
    *,
    traces: TraceStoreProtocol | str | Path | None = None,
    admin: AdminRoutes | None = None,
    title: str = "reactifact workspaces",
    version: str = "0.1.0",
    description: str = "",
    contracts: bool = True,
    gzip: bool = True,
    lifespan: Callable[[Any], AbstractAsyncContextManager[Any]] | None = None,
    **fastapi_kwargs: Any,
) -> Any:
    """A FastAPI app that mounts every workspace and one shared trace store.

    Each workspace gets `prefix + "/api"` for its pipeline/chat routes and
    `prefix` for its traces/contracts pages. `traces` is the one store every
    dashboard reads. A path creates a SQLite `TraceStore`; an instance is owned
    by this composition root, which closes it once at shutdown (a
    `PostgresStore` has no `close`).

    `admin=` adds an unscoped trace dashboard at that prefix. It requires
    either `dependencies` (an auth guard) or Basic `username`/`password`:
    trace pages contain full prompts and artifact contents.
    """
    from .._extras import require_extra

    require_extra("web.create_workspace_app", "fastapi", "web")

    from fastapi import FastAPI
    from fastapi.middleware.gzip import GZipMiddleware

    if not workspaces:
        raise ValueError("create_workspace_app requires at least one workspace")

    mounts = [workspace.mount for workspace in workspaces]
    if len(set(mounts)) != len(mounts):
        raise ValueError(f"duplicate workspace prefixes: {mounts!r}")
    scopes = [workspace.effective_workspace_id for workspace in workspaces]
    if len(set(scopes)) != len(scopes):
        raise ValueError(f"duplicate workspace_id values: {scopes!r}")

    if traces is None:
        traces = workspaces[0].app.trace_store
    if traces is None:
        raise ValueError("create_workspace_app requires traces=...")
    if isinstance(traces, (str, Path)):
        from ..tracing import TraceStore

        traces = TraceStore(str(traces))
    store = cast(Any, traces)
    if store is None:
        raise ValueError("create_workspace_app requires traces=...")

    # Bind the shared store to apps that did not configure one themselves.
    from ..tracing import Tracer

    for workspace in workspaces:
        effective_scope = workspace.effective_workspace_id
        if workspace.app.workspace_id and workspace.app.workspace_id != effective_scope:
            raise ValueError(
                f"workspace {effective_scope!r} conflicts with the app's "
                f"workspace_id={workspace.app.workspace_id!r}"
            )
        workspace.app.workspace_id = effective_scope
        chat = workspace.chat
        if chat is not None:
            if chat.workspace_id and chat.workspace_id != effective_scope:
                raise ValueError(
                    f"workspace {effective_scope!r} conflicts with the chat's "
                    f"workspace_id={chat.workspace_id!r}"
                )
            chat.workspace_id = effective_scope
            engine = getattr(chat, "_engine", None)
            if engine is not None:
                engine.workspace_id = effective_scope

        if workspace.app.trace_store is not None and (
            workspace.app.trace_store is not store
        ):
            raise ValueError(
                f"workspace {effective_scope!r} writes to a "
                "different trace store than the one passed to "
                "create_workspace_app(traces=...)"
            )
        if workspace.app.trace_store is None:
            workspace.app.trace_store = store
        if workspace.app.tracer is None:
            tracer = Tracer(sink=store)
            workspace.app.tracer = tracer
            chat = workspace.chat
            if chat is not None:
                if chat.tracer is None:
                    chat.tracer = tracer
                # Chat's turn engine keeps its own reference; update it so the
                # shared store actually receives this workspace's runs.
                engine = getattr(chat, "_engine", None)
                if engine is not None and getattr(engine, "_tracer", None) is None:
                    engine._tracer = tracer
        if workspace.chat is not None and workspace.chat.trace_store is None:
            workspace.chat.trace_store = store

    user_lifespan = lifespan or fastapi_kwargs.pop("lifespan", None)

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            for workspace in workspaces:
                await stack.enter_async_context(workspace.app)
                chat = workspace.chat
                if chat is not None and getattr(chat, "_parent_app", None) is not (
                    workspace.app
                ):
                    await stack.enter_async_context(chat)
            if user_lifespan is not None:
                await stack.enter_async_context(user_lifespan(app))
            try:
                yield
            finally:
                _close(store)

    app = FastAPI(
        title=title,
        version=version,
        description=description,
        lifespan=_lifespan,
        **fastapi_kwargs,
    )
    install_request_id(app)

    for workspace in workspaces:
        mount = workspace.mount
        api_prefix = f"{mount}/api"
        deps = list(workspace.dependencies)
        has_chat = workspace.chat is not None

        app.include_router(
            create_pipeline_router(
                workspace.app,
                prefix=api_prefix,
                routes_override=workspace.routes,
                request_factory=workspace.request_factory,
                with_health=not has_chat,
            ),
            dependencies=deps,
            tags=[workspace.effective_workspace_id],
        )
        if workspace.chat is not None:
            app.include_router(
                create_chat_router(
                    workspace.chat,
                    prefix=api_prefix,
                    routes_override=workspace.chat_routes,
                    request_factory=(
                        workspace.chat_request_factory or workspace.request_factory
                    ),
                ),
                dependencies=deps,
                tags=[workspace.effective_workspace_id],
            )

        from ..tracing.web import create_trace_router

        app.include_router(
            create_trace_router(store, scope=workspace.effective_workspace_id),
            prefix=mount,
            dependencies=deps,
            tags=[workspace.effective_workspace_id],
        )

        if contracts and workspace.contracts:
            from ..contracts.web import create_contracts_router

            app.include_router(
                create_contracts_router(
                    workspace.app.describe,
                    prefix=mount,
                    title=f"{workspace.effective_workspace_id} contracts",
                ),
                dependencies=deps,
                tags=[workspace.effective_workspace_id],
            )

    if admin is not None:
        if not admin.dependencies and not (admin.username and admin.password):
            raise ValueError(
                "admin= requires dependencies= or username=/password=; "
                "trace pages contain prompts and artifact contents"
            )
        admin_prefix = _normalize_prefix(admin.prefix)
        if admin_prefix in mounts:
            raise ValueError(
                f"admin prefix {admin.prefix!r} collides with a workspace mount"
            )
        from ..tracing.web import create_trace_router

        app.include_router(
            create_trace_router(
                store,
                username=admin.username,
                password=admin.password,
            ),
            prefix=admin_prefix,
            dependencies=list(admin.dependencies),
            tags=["admin"],
        )

    install_error_handlers(app)
    if gzip:
        app.add_middleware(GZipMiddleware, minimum_size=1024)
    return app


__all__ = ["AdminRoutes", "Workspace", "create_workspace_app"]
