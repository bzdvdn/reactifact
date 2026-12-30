"""FastAPI router for viewing traces (§54).

Mounted in the app: `app.include_router(create_trace_router(store))`.
Serves a JSON API (`/api/traces`, `/api/traces/{id}`, `/api/tags`), a `/traces`
list, and a trace page `/traces/{id}` (templates in `templates/`). Polling
provides "real time".

Beyond reading, the router is the **review surface**: a reviewer attaches tags
(+ notes) to a run from the UI, so runs can later be found by tag and acted on
(prompt/behaviour fixes). Assignments are persisted by the store, not the
runtime.

The router works against any `TraceStoreProtocol` — SQLite (`TraceStore`) or
Postgres (`PostgresStore`) — both have async `query`/`get` and the annotation
methods.

FastAPI is imported lazily inside `create_trace_router`: the module itself and the whole
`tracing` package do not require fastapi installed — it is needed only where
the router is created (a web app).
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

from .columns import TraceColumn
from .diff import diff_traces, diff_traces_many
from .events import TraceEvent
from .models import RunTrace
from .store import TraceStoreProtocol
from .timeline import build_session_timeline

if TYPE_CHECKING:
    from fastapi import APIRouter, Request

_TEMPLATES = Path(__file__).parent / "templates"
T = TypeVar("T")


def _mount_base(request: Request, logical_path: str) -> str:
    """Path prefix this router is mounted under — ``include_router(prefix=…)``
    and/or the ASGI ``root_path`` — so templates can emit prefix-aware
    absolute URLs (``/*`` links and ``fetch`` paths) instead of assuming the
    service sits at the origin root.

    The prefix is everything before the *last* occurrence of this route's first
    logical segment (``/traces`` / ``/sessions``) in the request path. The last
    occurrence — not the first — because the mount prefix may itself contain
    that segment (``prefix="/api/traces"`` → ``/api/traces/traces``), while the
    route's own segment is always the one nearest the path parameters.
    """
    root_path = request.scope.get("root_path", "") or ""
    marker = "/" + logical_path.strip("/").split("/")[0]
    index = request.url.path.rfind(marker)
    return root_path + (request.url.path[:index] if index > 0 else "")


def _link_target(request: Request, target: str | None, logical_path: str) -> str:
    """Resolve an optional sibling-surface link relative to the router mount."""
    if not target:
        return ""
    if target.startswith(("http://", "https://", "//", "/")):
        return target
    base = _mount_base(request, logical_path).rstrip("/")
    return f"{base}/{target.lstrip('/')}"


def _render_page(
    request: Request, filename: str, logical_path: str, **replacements: str
) -> str:
    """Read a UI template and fill ``__BASE__`` (mount prefix) plus any
    caller placeholders (e.g. ``__RUN_ID__``)."""
    text = (_TEMPLATES / filename).read_text(encoding="utf-8")
    text = text.replace("__BASE__", _mount_base(request, logical_path))
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


class TagAssign(BaseModel):
    tag: str = Field(min_length=1, max_length=64)
    note: str = ""
    color: str = ""


class BulkTag(BaseModel):
    run_ids: list[str] = Field(min_length=1)
    tag: str = Field(min_length=1, max_length=64)
    note: str = ""
    color: str = ""


class BulkUntag(BaseModel):
    run_ids: list[str] = Field(min_length=1)
    tag: str = Field(min_length=1, max_length=64)


class BulkDelete(BaseModel):
    run_ids: list[str] = Field(min_length=1, max_length=500)


class TagUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    color: str = ""


class TagPatch(BaseModel):
    new_name: str | None = Field(default=None, min_length=1, max_length=64)
    color: str | None = None


class QuarantineDispositionRequest(BaseModel):
    marker_id: str = Field(min_length=1)
    disposition: Literal["acknowledged", "compensated", "released", "expired"]
    actor: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    note: str = ""
    scope: str | None = None
    session_id: str | None = None


@runtime_checkable
class _SupportsGetMany(Protocol):
    async def get_many(
        self,
        trace_ids: Sequence[str],
        *,
        span_limit: int | None = 500,
        span_offset: int = 0,
    ) -> list[RunTrace]: ...


@runtime_checkable
class _SupportsArtifactRuns(Protocol):
    async def artifact_runs(
        self,
        artifact_id: str,
        *,
        scope: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]: ...


@runtime_checkable
class _SupportsDeleteRuns(Protocol):
    async def delete_runs(self, run_ids: list[str]) -> int: ...


@runtime_checkable
class _SupportsDeleteRun(Protocol):
    async def delete_run(self, trace_id: str) -> bool: ...


@runtime_checkable
class _SupportsDeleteSession(Protocol):
    async def delete_session(self, session_id: str) -> int: ...


async def _sse_event_stream(
    store: Any,
    *,
    scope: str | None = None,
    session_id: str | None = None,
    last_event_id: int | None = None,
    is_disconnected: Callable[[], bool | Awaitable[bool]] | None = None,
    heartbeat: float = 15.0,
) -> AsyncIterator[str]:
    """SSE frames for store change events (also usable without FastAPI)."""
    import inspect

    async def closed() -> bool:
        if is_disconnected is None:
            return False
        result = is_disconnected()
        if inspect.isawaitable(result):
            return bool(await result)
        return bool(result)

    yield ": connected\n\n"
    subscribe = getattr(store, "subscribe", None)
    if not callable(subscribe):
        while not await closed():
            await asyncio.sleep(heartbeat)
            yield ": ping\n\n"
        return
    iterator = subscribe()
    try:
        while not await closed():
            try:
                event = await asyncio.wait_for(iterator.__anext__(), timeout=heartbeat)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            except StopAsyncIteration:
                break
            if not isinstance(event, TraceEvent):
                continue
            if scope and event.scope and event.scope != scope:
                continue
            if session_id and event.session_id and event.session_id != session_id:
                continue
            if last_event_id is not None and event.cursor <= last_event_id:
                continue
            yield (
                f"id: {event.cursor}\n"
                f"data: {json.dumps(event.to_payload(), ensure_ascii=False)}\n\n"
            )
    finally:
        aclose = getattr(iterator, "aclose", None)
        if callable(aclose):
            await aclose()


def create_trace_router(
    store: TraceStoreProtocol,
    *,
    scope: str | None = None,
    columns: Sequence[TraceColumn] | None = None,
    dashboard_id: str | None = None,
    username: str | None = None,
    password: str | None = None,
    contracts_url: str | None = None,
    export_limit: int = 500,
    max_detail_spans: int = 500,
    max_mermaid_spans: int = 200,
    max_mermaid_nodes: int | None = 120,
    max_mermaid_edges: int | None = 240,
    max_concurrent_reads: int | None = 2,
) -> APIRouter:
    """Router over a trace store (SQLite or Postgres).

    `scope=` binds the router to one workspace: list/export/sessions filter by
    it, and every detail/mutation endpoint returns 404 for a run from another
    scope. Leave it `None` for the historical unscoped dashboard (the `?scope=`
    query parameter still works there, e.g. for an admin view).

    `columns` adds configurable, artifact-derived columns to the traces table
    (see `TraceColumn` / `chat_columns()`): each names an agent/artifact
    type/field, computed server-side per run and shown in the UI (which can
    hide/reorder them).

    `dashboard_id=` namespaces the browser-side table preferences (visible
    columns and saved views) so several trace routers can share one origin and
    store without overwriting each other's UI state. Mount each dashboard on a
    distinct router prefix; omit `dashboard_id` to keep the historical shared
    localStorage keys.

    Returns `fastapi.APIRouter`; fastapi is imported here (lazily)
    so that `reactifact.tracing.web` works without it.

    If `username`/`password` are set — all handlers (including UI pages)
    are protected with HTTP Basic auth. Traces contain full prompts and
    artifact contents — do not expose them without auth.
    """
    import secrets

    from .._extras import require_extra

    require_extra("tracing.web.create_trace_router", "fastapi", "web")

    from fastapi import APIRouter, Depends, HTTPException, Query, Request
    from fastapi.responses import (
        HTMLResponse,
        JSONResponse,
        Response,
        StreamingResponse,
    )

    # `from __future__ import annotations` keeps every hint a string, resolved
    # against this module's globals at decoration time; fastapi is imported
    # lazily here, so publish the names the page handlers annotate with.
    globals()["Request"] = Request
    from fastapi.security import HTTPBasic, HTTPBasicCredentials

    bound_scope = scope

    dependencies = []
    if username is not None and password is not None:
        security = HTTPBasic(auto_error=False)
        expected_user = username
        expected_pass = password

        def _check(
            credentials: HTTPBasicCredentials | None = Depends(  # noqa: B008
                security
            ),
        ) -> None:
            if credentials is None or not (
                secrets.compare_digest(credentials.username, expected_user)
                and secrets.compare_digest(credentials.password, expected_pass)
            ):
                raise HTTPException(
                    status_code=401,
                    detail="Unauthorized",
                    headers={"WWW-Authenticate": "Basic"},
                )

        dependencies = [Depends(_check)]

    router = APIRouter(dependencies=dependencies)
    # Immutable runs: cache the (bounded) diagram source per trace/limits.
    diagram_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
    read_gate = (
        asyncio.Semaphore(max_concurrent_reads)
        if max_concurrent_reads is not None
        else None
    )

    async def _read(coro: Awaitable[T]) -> T:
        if read_gate is None:
            return await coro
        async with read_gate:
            return await coro

    def _effective_scope(requested: str | None) -> str | None:
        """A bound router ignores `?scope=`; an unscoped one honors it."""
        return bound_scope if bound_scope is not None else requested

    async def _scoped_trace(
        trace_id: str,
        *,
        span_limit: int | None = 0,
        span_offset: int = 0,
    ) -> RunTrace:
        trace = await _read(
            store.get(trace_id, span_limit=span_limit, span_offset=span_offset)
        )
        if trace is None or (bound_scope is not None and trace.scope != bound_scope):
            raise HTTPException(status_code=404, detail="trace not found")
        return trace

    async def _read_many(
        trace_ids: Sequence[str],
        *,
        span_limit: int | None = max_detail_spans,
    ) -> list[RunTrace]:
        if isinstance(store, _SupportsGetMany):
            return await _read(store.get_many(list(trace_ids), span_limit=span_limit))
        out: list[RunTrace] = []
        for trace_id in trace_ids:
            trace = await _read(store.get(trace_id, span_limit=span_limit))
            if trace is not None:
                out.append(trace)
        return out

    async def _scoped_ids(run_ids: list[str]) -> list[str]:
        if bound_scope is None:
            return run_ids
        traces = await _read_many(run_ids, span_limit=0)
        return [trace.id for trace in traces if trace.scope == bound_scope]

    async def _require_session(session_id: str) -> None:
        listed = await _read(
            store.query(session_id=session_id, scope=bound_scope, limit=1, offset=0)
        )
        if not listed["items"]:
            raise HTTPException(status_code=404, detail="session not found")

    async def _timeline(
        session_id: str,
        *,
        include_artifacts: bool = True,
        include_spans: bool = True,
    ) -> dict[str, Any]:
        listed = await _read(
            store.query(
                session_id=session_id,
                scope=bound_scope,
                sort="started_at",
                order="asc",
                limit=1000,
                offset=0,
            )
        )
        if not listed["items"]:
            raise HTTPException(status_code=404, detail="session not found")
        traces = [
            trace
            for trace in await _read_many(
                [row["id"] for row in listed["items"]],
                span_limit=max_detail_spans,
            )
            if bound_scope is None or trace.scope == bound_scope
        ]
        if not traces:
            raise HTTPException(status_code=404, detail="session not found")
        timeline = build_session_timeline(session_id, traces)
        if not include_artifacts or not include_spans:
            for run in timeline.get("runs", []):
                if not include_artifacts:
                    run["reads"] = []
                    run["writes"] = []
                    run["relations"] = []
                if not include_spans:
                    run["spans"] = []
        return timeline

    # ---- reads ------------------------------------------------------------- #

    @router.get("/api/traces")
    async def list_traces(
        session_id: str | None = Query(default=None),
        scope: str | None = Query(default=None),
        outcome: str | None = Query(default=None),
        branch: str | None = Query(default=None),
        parent_run_id: str | None = Query(default=None),
        tag: list[str] | None = Query(default=None),  # noqa: B008
        tag_mode: str = Query(default="any", pattern="^(any|all)$"),
        q: str | None = Query(default=None),
        agent: str | None = Query(default=None),
        has_errors: bool | None = Query(default=None),
        min_duration_ms: float | None = Query(default=None, ge=0),
        max_duration_ms: float | None = Query(default=None, ge=0),
        min_tokens: int | None = Query(default=None, ge=0),
        max_tokens: int | None = Query(default=None, ge=0),
        sort: str = Query(default="started_at"),
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
        limit: int = Query(default=25, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return await _read(
            store.query(
                session_id=session_id,
                scope=_effective_scope(scope),
                outcome=outcome,
                branch=branch,
                parent_run_id=parent_run_id,
                tags=tag,
                tag_mode=tag_mode,
                q=q,
                agent=agent,
                has_errors=has_errors,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
                min_tokens=min_tokens,
                max_tokens=max_tokens,
                sort=sort,
                order=order,
                columns=columns,
                limit=limit,
                offset=offset,
            )
        )

    @router.get("/api/events", response_model=None)
    async def trace_events(
        request: Request,
        scope: str | None = Query(default=None),
        session_id: str | None = Query(default=None),
    ) -> Any:
        """Server-Sent Events stream of trace-store changes (live dashboards)."""
        effective_scope = _effective_scope(scope)
        raw_last = request.headers.get("last-event-id") or request.query_params.get(
            "last_event_id"
        )
        try:
            last_event_id = int(raw_last) if raw_last else None
        except ValueError:
            last_event_id = None

        async def stream() -> AsyncIterator[str]:
            async for frame in _sse_event_stream(
                store,
                scope=effective_scope,
                session_id=session_id,
                last_event_id=last_event_id,
                is_disconnected=request.is_disconnected,
            ):
                yield frame

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ``response_model=None`` is required: the module uses ``from __future__
    # import annotations`` and imports fastapi lazily here, so the ``->
    # JSONResponse`` return annotation stays an unresolvable forward ref and
    # FastAPI would fail to build ``/openapi.json``.
    @router.get("/api/traces/export", response_model=None)
    async def export_traces(
        session_id: str | None = Query(default=None),
        scope: str | None = Query(default=None),
        outcome: str | None = Query(default=None),
        branch: str | None = Query(default=None),
        parent_run_id: str | None = Query(default=None),
        tag: list[str] | None = Query(default=None),  # noqa: B008
        tag_mode: str = Query(default="any", pattern="^(any|all)$"),
        q: str | None = Query(default=None),
        agent: str | None = Query(default=None),
        has_errors: bool | None = Query(default=None),
        min_duration_ms: float | None = Query(default=None, ge=0),
        max_duration_ms: float | None = Query(default=None, ge=0),
        min_tokens: int | None = Query(default=None, ge=0),
        max_tokens: int | None = Query(default=None, ge=0),
        ids: list[str] | None = Query(default=None),  # noqa: B008
        sort: str = Query(default="started_at"),
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
        format: str = Query(default="json", pattern="^(json|jsonl)$"),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> Any:
        """Full traces (spans, LLM calls, annotations) for the current filter."""
        effective_scope = _effective_scope(scope)
        if ids:
            selected_ids = (await _scoped_ids(list(ids)))[: min(limit, export_limit)]
            traces = await _read_many(selected_ids, span_limit=max_detail_spans)
        else:
            listed = await _read(
                store.query(
                    session_id=session_id,
                    scope=effective_scope,
                    outcome=outcome,
                    branch=branch,
                    parent_run_id=parent_run_id,
                    tags=tag,
                    tag_mode=tag_mode,
                    q=q,
                    agent=agent,
                    has_errors=has_errors,
                    min_duration_ms=min_duration_ms,
                    max_duration_ms=max_duration_ms,
                    min_tokens=min_tokens,
                    max_tokens=max_tokens,
                    sort=sort,
                    order=order,
                    limit=min(limit, export_limit),
                    offset=0,
                )
            )
            traces = await _read_many(
                [row["id"] for row in listed["items"]],
                span_limit=max_detail_spans,
            )
        items = [trace.to_dict() for trace in traces]
        if format == "jsonl":
            body = "\n".join(
                json.dumps(item, ensure_ascii=False, default=str) for item in items
            )
            if body:
                body += "\n"
            return Response(
                content=body,
                media_type="application/x-ndjson",
                headers={
                    "Content-Disposition": (
                        'attachment; filename="reactifact-traces.jsonl"'
                    )
                },
            )
        payload = {
            "exported_at": datetime.now(UTC).isoformat(),
            "filters": {
                "session_id": session_id,
                "outcome": outcome,
                "tags": tag or [],
                "tag_mode": tag_mode,
                "q": q,
                "agent": agent,
                "has_errors": has_errors,
            },
            "count": len(items),
            "items": items,
        }
        return JSONResponse(
            content=payload,
            headers={
                "Content-Disposition": 'attachment; filename="reactifact-traces.json"'
            },
        )

    @router.get("/api/sessions")
    async def list_sessions(
        scope: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return await _read(
            store.sessions(
                scope=_effective_scope(scope), q=q, limit=limit, offset=offset
            )
        )

    @router.get("/api/hitl")
    async def list_hitl_questions(
        scope: str | None = Query(default=None),
        session_id: str | None = Query(default=None),
        status: str | None = Query(
            default=None, pattern="^(waiting|answered|expired)$"
        ),
        kind: str | None = Query(default=None),
        q: str | None = Query(default=None),
        agent: str | None = Query(default=None),
        requested_by: str | None = Query(default=None),
        answered_by: str | None = Query(default=None),
        min_wait_ms: float | None = Query(default=None, ge=0),
        sort: str = Query(default="asked_at"),
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
        limit: int = Query(default=25, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return await _read(
            store.hitl_questions(
                scope=_effective_scope(scope),
                session_id=session_id,
                status=status,
                kind=kind,
                q=q,
                agent=agent,
                requested_by=requested_by,
                answered_by=answered_by,
                min_wait_ms=min_wait_ms,
                sort=sort,
                order=order,
                limit=limit,
                offset=offset,
            )
        )

    @router.get("/api/quarantine")
    async def list_quarantine_queue(
        scope: str | None = Query(default=None),
        session_id: str | None = Query(default=None),
        status: str | None = Query(
            default=None,
            pattern="^(unresolved|resolved|acknowledged|compensated|released|expired)$",
        ),
        owner: str | None = Query(default=None),
        q: str | None = Query(default=None),
        min_age_ms: float | None = Query(default=None, ge=0),
        sort: str = Query(default="asked_at"),
        order: str = Query(default="desc", pattern="^(asc|desc)$"),
        limit: int = Query(default=25, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return await _read(
            store.quarantine_queue(
                scope=_effective_scope(scope),
                session_id=session_id,
                status=status,
                owner=owner,
                q=q,
                min_age_ms=min_age_ms,
                sort=sort,
                order=order,
                limit=limit,
                offset=offset,
            )
        )

    @router.post("/api/quarantine/disposition")
    async def set_quarantine_disposition(
        payload: QuarantineDispositionRequest,
    ) -> dict[str, Any]:
        action_scope = bound_scope if bound_scope is not None else payload.scope
        updated = await store.record_quarantine_disposition(
            payload.marker_id,
            disposition=payload.disposition,
            actor=payload.actor,
            reason=payload.reason,
            note=payload.note,
            scope=action_scope,
            session_id=payload.session_id,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="quarantine marker not found")
        return updated

    @router.get("/api/sessions/{session_id}/runs")
    async def list_session_runs(
        session_id: str,
        limit: int = Query(default=200, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        listed = await _read(
            store.query(
                session_id=session_id,
                scope=bound_scope,
                sort="started_at",
                order="asc",
                limit=limit,
                offset=offset,
            )
        )
        if not listed["items"] and offset == 0:
            raise HTTPException(status_code=404, detail="session not found")
        return listed

    @router.get("/api/sessions/{session_id}/timeline")
    async def session_timeline(
        session_id: str,
        include_artifacts: bool = Query(default=True),
        include_spans: bool = Query(default=True),
    ) -> dict[str, Any]:
        return await _timeline(
            session_id,
            include_artifacts=include_artifacts,
            include_spans=include_spans,
        )

    @router.get("/api/columns")
    async def list_columns() -> dict[str, Any]:
        items = [{"label": column.label} for column in (columns or [])]
        return {"items": items, "total": len(items)}

    @router.get("/api/traces/compare")
    async def compare_traces(
        ids: list[str] = Query(min_length=2, max_length=8),  # noqa: B008
        baseline: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """Compare 2–8 runs against a baseline (defaults to the first id)."""
        unique_ids = list(dict.fromkeys(ids))
        if len(unique_ids) < 2:
            raise HTTPException(
                status_code=422, detail="compare requires at least two distinct ids"
            )
        baseline_id = baseline or unique_ids[0]
        if baseline_id not in unique_ids:
            raise HTTPException(
                status_code=422, detail="baseline must be one of the compared ids"
            )
        traces = await _read_many(unique_ids, span_limit=max_detail_spans)
        by_id = {trace.id: trace for trace in traces}
        missing = [trace_id for trace_id in unique_ids if trace_id not in by_id]
        if missing:
            raise HTTPException(
                status_code=404, detail=f"trace not found: {missing[0]}"
            )
        ordered = [by_id[trace_id] for trace_id in unique_ids]
        data = diff_traces_many(ordered, baseline=baseline_id)
        if columns:
            fields_by_run: dict[str, dict[str, str]] = {}
            for trace_id in unique_ids:
                fields_by_run[trace_id] = await _read(
                    store.field_values(trace_id, columns)
                )
            data["fields"] = fields_by_run
            data["fields_diff"] = {
                field: {
                    trace_id: fields_by_run[trace_id].get(field)
                    for trace_id in unique_ids
                }
                for field in sorted(
                    {field for fields in fields_by_run.values() for field in fields}
                )
                if len({fields_by_run[trace_id].get(field) for trace_id in unique_ids})
                > 1
            }
        return data

    @router.get("/api/traces/{trace_id}")
    async def get_trace(
        trace_id: str,
        span_limit: int = Query(default=max_detail_spans, ge=0),
        span_offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        trace = await _scoped_trace(
            trace_id, span_limit=span_limit, span_offset=span_offset
        )
        data = trace.to_dict()
        if columns:
            data["fields"] = await _read(store.field_values(trace_id, columns))
        return data

    @router.get("/api/traces/{trace_id}/scenario")
    async def trace_scenario(
        trace_id: str,
        seed_type: list[str] | None = Query(default=None),  # noqa: B008
        exclude_seed_type: list[str] | None = Query(default=None),  # noqa: B008
        redact_field: list[str] | None = Query(default=None),  # noqa: B008
        max_string_chars: int | None = Query(default=None, ge=0),
    ) -> dict[str, Any]:
        """Export a `TraceScenario` fixture for this run (UI/CLI parity)."""
        from ..testing.exceptions import ScenarioError
        from ..testing.trace_scenario import scenario_from_trace

        trace = await _scoped_trace(trace_id, span_limit=None)
        try:
            scenario = scenario_from_trace(
                trace,
                include_seed_types=seed_type,
                exclude_seed_types=exclude_seed_type,
                redact_fields=redact_field or (),
                max_string_chars=max_string_chars,
            )
        except (ScenarioError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return scenario.to_dict()

    @router.get("/api/artifacts/{artifact_id}/runs")
    async def artifact_runs(
        artifact_id: str,
        scope: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if not isinstance(store, _SupportsArtifactRuns):
            raise HTTPException(
                status_code=501, detail="store does not support artifact history"
            )
        return await _read(
            store.artifact_runs(
                artifact_id,
                scope=_effective_scope(scope),
                limit=limit,
                offset=offset,
            )
        )

    @router.get("/api/traces/{trace_id}/compare")
    async def compare_trace(
        trace_id: str,
        with_id: str = Query(alias="with"),
    ) -> dict[str, Any]:
        left = await _scoped_trace(trace_id, span_limit=max_detail_spans)
        right = await _scoped_trace(with_id, span_limit=max_detail_spans)
        data = diff_traces(left, right).to_dict()
        if columns:
            left_fields = await _read(store.field_values(trace_id, columns))
            right_fields = await _read(store.field_values(with_id, columns))
            data["left_fields"] = left_fields
            data["right_fields"] = right_fields
            data["fields_diff"] = {
                field: {
                    "left": left_fields.get(field),
                    "right": right_fields.get(field),
                }
                for field in sorted(set(left_fields) | set(right_fields))
                if left_fields.get(field) != right_fields.get(field)
            }
        return data

    @router.get("/api/traces/{trace_id}/children")
    async def list_trace_children(
        trace_id: str,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        await _scoped_trace(trace_id)
        listed = await _read(
            store.query(
                parent_run_id=trace_id,
                scope=bound_scope,
                sort="started_at",
                order="asc",
                limit=limit,
                offset=offset,
            )
        )
        return {"items": listed["items"], "total": listed["total"]}

    @router.get("/api/traces/{trace_id}/tags")
    async def get_trace_tags(trace_id: str) -> dict[str, Any]:
        trace = await _scoped_trace(trace_id)
        return {"items": [a.model_dump(mode="json") for a in trace.annotations]}

    @router.get("/api/traces/{trace_id}/diagram")
    async def get_trace_diagram(
        trace_id: str, sequence: bool = Query(default=True)
    ) -> dict[str, Any]:
        from ..viz import trace_provenance_graph, trace_to_mermaid

        cache_key = (
            trace_id,
            max_mermaid_spans,
            max_mermaid_nodes,
            max_mermaid_edges,
            sequence,
        )
        cached = diagram_cache.get(cache_key)
        if cached is not None:
            diagram_cache.move_to_end(cache_key)
            return cached
        trace = await _scoped_trace(trace_id, span_limit=max_mermaid_spans)
        provenance, graph_truncated = trace_provenance_graph(
            trace,
            max_nodes=max_mermaid_nodes,
            max_edges=max_mermaid_edges,
            clickable=True,
        )
        result = {
            "mermaid": trace_to_mermaid(trace) if sequence else "",
            "provenance": provenance,
            "truncated": trace.has_more_spans,
            "graph_truncated": graph_truncated,
            "has_relations": any(span.relations for span in trace.spans),
            "span_total": trace.span_total,
            "span_limit": max_mermaid_spans,
        }
        diagram_cache[cache_key] = result
        if len(diagram_cache) > 128:
            diagram_cache.popitem(last=False)
        return result

    # ---- annotation writes ------------------------------------------------- #

    @router.post("/api/traces/tags")
    async def bulk_tag(body: BulkTag) -> dict[str, Any]:
        run_ids = await _scoped_ids(body.run_ids)
        if not run_ids:
            raise HTTPException(status_code=404, detail="trace not found")
        count = await store.tag_runs(
            run_ids, body.tag, note=body.note, color=body.color
        )
        return {"tagged": count}

    @router.post("/api/traces/tags/remove")
    async def bulk_untag(body: BulkUntag) -> dict[str, Any]:
        run_ids = await _scoped_ids(body.run_ids)
        if not run_ids:
            raise HTTPException(status_code=404, detail="trace not found")
        count = await store.untag_runs(run_ids, body.tag)
        return {"untagged": count}

    @router.post("/api/traces/{trace_id}/tags")
    async def assign_tag(trace_id: str, body: TagAssign) -> dict[str, Any]:
        await _scoped_trace(trace_id)
        count = await store.tag_runs(
            [trace_id], body.tag, note=body.note, color=body.color
        )
        if count == 0:
            raise HTTPException(status_code=404, detail="trace not found")
        return {"tagged": count}

    @router.delete("/api/traces/{trace_id}/tags/{tag}")
    async def remove_tag(trace_id: str, tag: str) -> dict[str, Any]:
        await _scoped_trace(trace_id)
        count = await store.untag_runs([trace_id], tag)
        return {"untagged": count}

    @router.post("/api/traces/delete")
    async def bulk_delete(body: BulkDelete) -> dict[str, Any]:
        run_ids = await _scoped_ids(list(dict.fromkeys(body.run_ids)))
        if not run_ids:
            raise HTTPException(status_code=404, detail="trace not found")
        if isinstance(store, _SupportsDeleteRuns):
            count = await store.delete_runs(run_ids)
        elif isinstance(store, _SupportsDeleteRun):
            count = 0
            for run_id in run_ids:
                if await store.delete_run(run_id):
                    count += 1
        else:
            raise HTTPException(status_code=501, detail="store cannot delete runs")
        for key in [key for key in diagram_cache if key[0] in set(run_ids)]:
            diagram_cache.pop(key, None)
        return {"deleted": count}

    @router.delete("/api/traces/{trace_id}")
    async def delete_trace(trace_id: str) -> dict[str, Any]:
        if not isinstance(store, _SupportsDeleteRun):
            raise HTTPException(status_code=501, detail="store cannot delete runs")
        await _scoped_trace(trace_id)
        if not await store.delete_run(trace_id):
            raise HTTPException(status_code=404, detail="trace not found")
        for key in [key for key in diagram_cache if key[0] == trace_id]:
            diagram_cache.pop(key, None)
        return {"deleted": 1}

    @router.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, Any]:
        if not isinstance(store, _SupportsDeleteSession):
            raise HTTPException(status_code=501, detail="store cannot delete sessions")
        if bound_scope is not None:
            listed = await _read(
                store.query(session_id=session_id, scope=bound_scope, limit=1)
            )
            if not listed["items"]:
                raise HTTPException(status_code=404, detail="session not found")
        count = await store.delete_session(session_id)
        if count == 0:
            raise HTTPException(status_code=404, detail="session not found")
        return {"deleted": count}

    # ---- tag vocabulary ---------------------------------------------------- #

    @router.get("/api/tags")
    async def list_tags() -> dict[str, Any]:
        items = await store.list_tags()
        return {"items": items, "total": len(items)}

    @router.post("/api/tags")
    async def create_tag(body: TagUpsert) -> dict[str, Any]:
        await store.set_tag_color(body.name, body.color)
        return {"ok": True}

    @router.patch("/api/tags/{name}")
    async def patch_tag(name: str, body: TagPatch) -> dict[str, Any]:
        if body.color is not None:
            await store.set_tag_color(name, body.color)
        if body.new_name is not None and body.new_name != name:
            await store.rename_tag(name, body.new_name)
        return {"ok": True}

    @router.delete("/api/tags/{name}")
    async def delete_tag(name: str) -> dict[str, Any]:
        await store.delete_tag(name)
        return {"ok": True}

    # ---- pages ------------------------------------------------------------- #

    @router.get("/traces/assets/app.css", include_in_schema=False)
    async def app_css() -> Response:
        return Response(
            (_TEMPLATES / "app.css").read_text(encoding="utf-8"),
            media_type="text/css",
        )

    @router.get("/traces/assets/favicon.svg", include_in_schema=False)
    async def favicon() -> Response:
        return Response(
            (_TEMPLATES / "favicon.svg").read_text(encoding="utf-8"),
            media_type="image/svg+xml",
        )

    @router.get("/traces/assets/live.js", include_in_schema=False)
    async def live_js() -> Response:
        return Response(
            (_TEMPLATES / "live.js").read_text(encoding="utf-8"),
            media_type="application/javascript",
        )

    @router.get("/traces", response_class=HTMLResponse)
    async def traces_list_page(request: Request) -> str:
        return _render_page(
            request,
            "ui.html",
            "/traces",
            __DASHBOARD_ID__=json.dumps(dashboard_id or ""),
        )

    @router.get("/sessions", response_class=HTMLResponse)
    async def sessions_list_page(request: Request) -> str:
        return _render_page(request, "sessions.html", "/sessions")

    @router.get("/hitl", response_class=HTMLResponse)
    async def hitl_inbox_page(request: Request) -> str:
        if request.query_params.get("tab") == "quarantine":
            return _render_page(request, "quarantine.html", "/hitl")
        return _render_page(request, "hitl.html", "/hitl")

    @router.get("/quarantine", response_class=HTMLResponse)
    async def quarantine_page(request: Request) -> str:
        return _render_page(request, "quarantine.html", "/quarantine")

    @router.get("/sessions/{session_id}", response_class=HTMLResponse)
    async def session_page(request: Request, session_id: str) -> str:
        await _require_session(session_id)
        return _render_page(
            request,
            "session.html",
            "/sessions/{session_id}",
            __SESSION_ID__=json.dumps(session_id),
        )

    @router.get("/traces/compare", response_class=HTMLResponse)
    async def traces_compare_page(request: Request) -> str:
        return _render_page(request, "compare.html", "/traces/compare")

    @router.get("/traces/{trace_id}", response_class=HTMLResponse)
    async def traces_run_page(request: Request, trace_id: str) -> str:
        # The shell only — detail and diagram are fetched by the page itself,
        # so a huge trace is never loaded twice (or at all) just to render HTML.
        # A bound router still rejects a foreign id before serving the shell.
        await _scoped_trace(trace_id)
        return _render_page(
            request,
            "ui_run.html",
            "/traces/{trace_id}",
            __RUN_ID__=json.dumps(trace_id),
            __CONTRACTS_URL__=json.dumps(
                _link_target(request, contracts_url, "/traces")
            ),
        )

    return router
