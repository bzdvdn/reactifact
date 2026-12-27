"""Shared web-adapter pieces: SSE, error mapping and route config."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel

from ..chat import ChatEvent, ChatEventKind

#: Canonical wire event names, one per `ChatEvent.kind`.
DEFAULT_EVENT_NAMES: dict[ChatEventKind, str] = {
    ChatEventKind.SESSION: "session",
    ChatEventKind.STATUS: "status",
    ChatEventKind.TOOL: "tool",
    ChatEventKind.MESSAGE: "message",
}


def _default_payload(event: ChatEvent) -> Mapping[str, Any]:
    """The canonical frame payloads (unchanged from before configurability)."""
    if event.kind == ChatEventKind.SESSION:
        return {"session_id": event.session_id}
    if event.kind in (ChatEventKind.STATUS, ChatEventKind.TOOL):
        payload: dict[str, Any] = {"message": event.message}
        if event.data:
            payload["data"] = event.data
        if event.source_kind:
            payload["source_kind"] = event.source_kind
        return payload
    return event.payload or {"reply": ""}


class ChatMessage(BaseModel):
    """Wire shape of an incoming user turn."""

    message: str
    session_id: str = ""


class ChatAnswerRequest(BaseModel):
    """Wire shape of a typed HITL answer for an existing pending question."""

    question_id: str
    answer: dict[str, Any] | str
    session_id: str = ""


@dataclass(frozen=True, slots=True)
class SSEEvent:
    """One transport-neutral Server-Sent-Events frame."""

    event: str
    data: Mapping[str, Any]
    id: str | None = None
    retry: int | None = None


def sse(
    event_type: str,
    data: Mapping[str, Any],
    *,
    id: str | None = None,
    retry: int | None = None,
) -> str:
    """Formats one Server-Sent-Events frame."""
    lines = [f"event: {event_type}"]
    if id:
        lines.append(f"id: {id}")
    if retry is not None:
        lines.append(f"retry: {retry}")
    lines.append(f"data: {json.dumps(dict(data), ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


async def sse_stream(
    events: AsyncIterable[SSEEvent],
    *,
    heartbeat: float | None = 15.0,
) -> AsyncIterator[str]:
    """Encode an `SSEEvent` stream, emitting `: ping` while it is idle.

    `heartbeat=None`/`0` disables keep-alives. A heartbeat never cancels the
    pending source item, so a slow producer survives an idle period. When the
    consumer stops early (e.g. a dropped `StreamingResponse`), the pending
    source item is cancelled by normal async-generator cleanup.
    """

    async def _next(it: AsyncIterator[SSEEvent]) -> SSEEvent:
        return await it.__anext__()

    iterator = aiter(events)
    pending = asyncio.ensure_future(_next(iterator))
    try:
        while True:
            if heartbeat and heartbeat > 0:
                done, _ = await asyncio.wait({pending}, timeout=heartbeat)
                if not done:
                    yield ": ping\n\n"
                    continue
            else:
                await asyncio.wait({pending})
            try:
                event = await pending
            except StopAsyncIteration:
                return
            pending = asyncio.ensure_future(_next(iterator))
            yield sse(event.event, dict(event.data), id=event.id, retry=event.retry)
    finally:
        if not pending.done():
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending


def create_sse_response(
    events: AsyncIterable[SSEEvent],
    *,
    heartbeat: float | None = 15.0,
    error_event: str | None = "error",
    done_event: str | None = "done",
    headers: Mapping[str, str] | None = None,
    **response_kwargs: Any,
) -> Any:
    """A FastAPI `StreamingResponse` over `SSEEvent`s.

    A producer exception becomes one `error` frame (`code`/`message`), followed
    by the optional `done` frame. A client disconnect is not turned into an
    error. FastAPI is imported lazily, like the rest of this module.
    """
    from fastapi.responses import StreamingResponse

    async def frames() -> AsyncIterator[str]:
        try:
            async for chunk in sse_stream(events, heartbeat=heartbeat):
                yield chunk
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — stream the failure, don't drop it
            if error_event:
                yield sse(
                    error_event,
                    {"code": type(exc).__name__, "message": str(exc)},
                )
        if done_event:
            yield sse(done_event, {})

    merged = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        **dict(headers or {}),
    }
    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers=merged,
        **response_kwargs,
    )


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def request_id_of(request: Any) -> str:
    """The request id assigned by `install_request_id`, or a fallback."""
    state = getattr(request, "state", None)
    value = getattr(state, "request_id", "") if state is not None else ""
    return value or request.headers.get("X-Request-ID") or uuid.uuid4().hex


def error_payload(
    exc: BaseException,
    request: Any,
    *,
    code: str | None = None,
    trace_id: str = "",
) -> dict[str, Any]:
    """The stable error envelope shared by domain errors and route failures."""
    request_id = request_id_of(request)
    state = getattr(request, "state", None)
    run_id = trace_id or (
        getattr(state, "reactifact_run_id", "") if state is not None else ""
    )
    run_id = run_id or request.headers.get("X-Reactifact-Run-Id", "")
    message = str(exc)
    return {
        "error": {
            "code": code or _snake(type(exc).__name__),
            "message": message,
            "request_id": request_id,
            "trace_id": run_id,
        },
    }


def install_request_id(app: Any) -> None:
    """Add `X-Request-ID` to every response and `request.state.request_id`."""

    @app.middleware("http")  # type: ignore[untyped-decorator]
    async def _request_id(request: Any, call_next: Any) -> Any:
        value = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = value
        response = await call_next(request)
        response.headers.setdefault("X-Request-ID", value)
        return response


def install_error_handlers(
    app: Any,
    *,
    extra: Mapping[type[Exception], int] | None = None,
) -> None:
    """Map reactifact domain errors to JSON HTTP responses.

    Call once on the FastAPI app (before serving). Defaults:
    `AuthorizationError` → 403, `GuardrailViolation` → 422,
    `QuotaExceeded` → 429, `MergeConflict` → 409. `extra` adds or overrides
    mappings (`{MyError: 418}`).

    The body is `{"error": {"code", "message", "request_id", "trace_id"}}`.
    Install `install_request_id(app)` as well for correlation headers.

    FastAPI is imported lazily, like the rest of this module.
    """
    from fastapi.responses import JSONResponse

    from ..authz import AuthorizationError
    from ..branching import MergeConflict
    from ..guardrails import GuardrailViolation
    from ..quota import QuotaExceeded

    statuses: dict[type[Exception], int] = {
        AuthorizationError: 403,
        GuardrailViolation: 422,
        QuotaExceeded: 429,
        MergeConflict: 409,
    }
    if extra:
        statuses.update(extra)

    for exc_type, status in statuses.items():

        async def handler(
            request: Any, exc: Exception, _status: int = status
        ) -> JSONResponse:
            payload = error_payload(exc, request)
            error = payload["error"]
            headers = {"X-Request-ID": error["request_id"]}
            if error["trace_id"]:
                headers["X-Reactifact-Run-Id"] = error["trace_id"]
            return JSONResponse(status_code=_status, content=payload, headers=headers)

        app.add_exception_handler(exc_type, handler)


@dataclass(frozen=True)
class PipelineRoutes:
    """Paths of the typed Pipeline HTTP adapter (relative to its prefix).

    Set a field to `None` to leave that route out and add your own.
    """

    run: str | None = "/run"
    stream: str | None = "/stream"
    health: str | None = "/health"


@dataclass(frozen=True)
class ChatRoutes:
    """Paths of the chat HTTP adapter (relative to its prefix).

    Defaults keep the historical canonical contract (`/chat/stream`,
    `/runs/{session_id}`). Pass a mapping/dataclass to match an existing API:

        ChatRoutes(
            stream="/chat/stream",
            invoke="/chat",
            answer="/chat/answer",
            history="/chat/history",
            clear="/chat/clear",
            clear_method="POST",
            history_messages=True,
        )

    `history`/`clear` may contain `{session_id}` (path parameter) or not (query
    parameter). `invoke` adds a non-streaming `POST`; `answer` adds a typed
    HITL resume endpoint; `history_messages=True` returns the thread as a list
    instead of the full history mapping.
    """

    stream: str | None = "/chat/stream"
    invoke: str | None = None
    answer: str | None = "/chat/answer"
    history: str | None = "/runs/{session_id}"
    clear: str | None = "/runs/{session_id}"
    health: str | None = "/health"
    clear_method: str = "DELETE"
    history_messages: bool = False


def _routes(default: Any, override: Any | None, kind: type[Any]) -> Any:
    if override is None:
        return default
    if isinstance(override, kind):
        return override
    return replace(default, **override)


def _check_path(value: str | None, name: str) -> None:
    if value is not None and not value.startswith("/"):
        raise ValueError(f"{name} route must start with '/': {value!r}")
