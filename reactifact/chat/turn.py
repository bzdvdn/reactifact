"""The low-level chat turn loop (`run_message`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from ..context import Context
from ..interrupt import AnswerValidationError, PendingQuestion, validate_answer
from ..invocation import Invocation
from ..request import reset_request, set_request
from ..runtime import Runtime
from ..streaming import ProgressEvent, ProgressKind
from ._log import logger
from .errors import ChatConfigError
from .events import ChatEvent, ChatEventKind, _fallback_payload
from .hooks import _call_create_message
from .reply import ChatReply


async def run_message(
    runtime: Runtime,
    text: str,
    *,
    user_message: type[BaseModel],
    reply: Callable[[Context, str], dict[str, Any]] | ChatReply,
    session_id: str = "",
    create_message: Callable[..., str] | None = None,
    status_kinds: Sequence[str] = (ProgressKind.STATUS, ProgressKind.TOOL),
    status_filter: Callable[[ProgressEvent], bool] | None = None,
    fallback_reply: str = "No reply assembled.",
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    on_message: Callable[[str], None] | None = None,
    resume: tuple[str, Any] | None = None,
) -> AsyncIterator[ChatEvent]:
    """Run one user turn: create the input artifact, stream status events,
    emit the terminal reply.

    `reply(ctx, msg_id) -> dict` adapts the app's state into the `message`
    payload (the only domain hook). Statuses are deduplicated so repeated
    progress announcements don't double-emit.

    `create_message(ctx, text) -> msg_id` overrides how the turn enters the
    context (default: create a `user_message` artifact) — HITL apps where a
    new turn resumes a pending question instead of appending a message
    (devops-style clarify) pass their own. Also accepts the 3-arg shape
    `create_message(ctx, text, session_id) -> msg_id` for a hook that needs
    the current turn's `session_id` (e.g. to stamp it onto the created
    artifact) and the 4-arg shape `create_message(ctx, text, session_id,
    request) -> msg_id` for per-request metadata (a category, tenant, user)
    — detected from the callable's own arity, so the 2-arg shape keeps
    working unchanged. During the hook `ctx.request` is the same mapping
    passed as `request=`, so a 2/3-arg hook can read it too without a
    `ContextVar` of its own.

    `status_kinds` selects which progress event kinds are forwarded
    (default: `status` and `tool`; `tool` becomes a `tool` frame, everything
    else a `status` frame). `status_filter(event)` can further filter on
    `event.data` — e.g. only the `agent` or one tool name the UI cares about.

    `resume=(question_id, answer)` enters the turn by answering a pending
    question instead of creating a user message: the answer is validated
    against `PendingQuestion.resolution_schema` and written with
    `ctx.resume(...)` before the runtime runs. Invalid answers raise
    `AnswerValidationError`; missing/already-answered questions raise
    `LookupError`/`ChatConfigError`. These also propagate instead of degrading
    to the fallback reply so callers can report 422/404/409.

    Errors never escape: a failed runtime/reply degrades to the `fallback_reply`
    `message` event (logged via `reactifact.chat` logger) so a web layer never
    delivers a 500 mid-stream.
    """
    forwarded = set(status_kinds)
    ctx = runtime.context
    try:
        token = set_request(request) if request is not None else None
        try:
            if resume is not None:
                question_id, answer = resume
                artifact = ctx.get(question_id)
                if artifact is None or not isinstance(artifact.data, PendingQuestion):
                    raise LookupError(
                        f"no pending question {question_id!r} in session {session_id!r}"
                    )
                if artifact.data.answered:
                    raise ChatConfigError(
                        f"question {question_id!r} is already answered"
                    )
                validated = validate_answer(artifact.data.resolution_schema, answer)
                ctx.resume(question_id, validated)
                msg_id = question_id
            elif create_message is not None:
                msg_id = _call_create_message(
                    create_message, ctx, text, session_id, request
                )
            else:
                msg_id = ctx.create(user_message(text=text, session_id=session_id)).id
            if on_message is not None:
                on_message(msg_id)
        finally:
            if token is not None:
                reset_request(token)
    except Exception as exc:
        if resume is not None and isinstance(
            exc, (AnswerValidationError, LookupError, ChatConfigError)
        ):
            raise
        logger.exception("chat.run_message: failed to enter the turn")
        yield ChatEvent(
            kind=ChatEventKind.MESSAGE,
            session_id=session_id,
            payload=_fallback_payload(fallback_reply),
        )
        return

    last: tuple[str, str, str] | None = None
    try:
        async for event in runtime.astream(request=request, invocation=invocation):
            if event.kind not in forwarded:
                continue
            if status_filter is not None and not status_filter(event):
                continue
            key = (
                str(event.kind),
                event.message,
                json.dumps(event.data, sort_keys=True, default=str),
            )
            if key == last:
                continue
            last = key
            frame_kind = (
                ChatEventKind.TOOL
                if event.kind == ProgressKind.TOOL
                else ChatEventKind.STATUS
            )
            yield ChatEvent(
                kind=frame_kind,
                session_id=session_id,
                message=event.message,
                data=dict(event.data),
                source_kind=str(event.kind),
            )
    except Exception as exc:
        from ..authz import AuthorizationError
        from ..guardrails import GuardrailViolation
        from ..quota import QuotaExceeded

        if isinstance(exc, (GuardrailViolation, AuthorizationError, QuotaExceeded)):
            # A refusal is a terminal answer, not a crashed turn.
            logger.warning(
                "chat.run_message: %s refused the turn: %s",
                type(exc).__name__,
                exc,
            )
            prefix = (
                "Request refused by a guardrail"
                if isinstance(exc, GuardrailViolation)
                else "Request refused"
            )
            yield ChatEvent(
                kind=ChatEventKind.MESSAGE,
                session_id=session_id,
                payload={"reply": f"{prefix}: {exc}", "waiting": False},
            )
            return
        # The runtime crashed — the context may be half-applied. Skip the reply
        # hook (it could echo stale state) and degregate to the honest fallback.
        logger.exception("chat.run_message: runtime crashed inside the turn")
        yield ChatEvent(
            kind=ChatEventKind.MESSAGE,
            session_id=session_id,
            payload=_fallback_payload(fallback_reply),
        )
        return
    try:
        payload = (
            reply.build(ctx, msg_id)
            if isinstance(reply, ChatReply)
            else reply(ctx, msg_id)
        )
    except Exception:
        logger.exception("chat.run_message: reply hook crashed")
        payload = _fallback_payload(fallback_reply)
    yield ChatEvent(
        kind=ChatEventKind.MESSAGE,
        session_id=session_id,
        payload=payload or _fallback_payload(fallback_reply),
    )


__all__ = ["run_message"]
