"""Small arity-aware helpers for the chat hooks and the turn key."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any

from ..context import Context
from ..request import CurrentRequest
from ..resources import ResourceContext


def _invocation_storage_key(session_id: str, key: str) -> str:
    """A chat turn's idempotency key is scoped to its session."""
    return f"{session_id}:{key}" if session_id else key


def _resolve(value: Any) -> Any:
    return value() if callable(value) else value


def _accepts_arg(func: Callable[..., Any], count: int) -> bool:
    """Whether `func` (already known callable) declares at least `count`
    positional-or-keyword parameters — used to detect the opt-in, per-request
    call shapes below without breaking the plain zero/two-arg factories that
    predate them. A callable whose signature can't be inspected (a builtin, a
    C extension) is assumed to be the old, arg-less shape."""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return len(params) >= count


def _resolve_with_session(
    value: Any,
    session_id: str,
    request: Mapping[str, Any] | None = None,
) -> Any:
    """Resolve a per-turn resources value.

    A callable receives a `ResourceContext` (session id + typed request) when it
    declares one parameter; zero-argument factories keep working.
    """
    if not callable(value):
        return value
    context = ResourceContext(
        session_id=session_id,
        request=CurrentRequest(request or {}),
    )
    return value(context) if _accepts_arg(value, 1) else value()


def _call_create_message(
    create_message: Callable[..., str],
    ctx: Context,
    text: str,
    session_id: str,
    request: Mapping[str, Any] | None = None,
) -> str:
    """Calls `create_message` with the widest shape it declares.

    Four params get `(ctx, text, session_id, request)`, three get
    `(ctx, text, session_id)`, and the pre-existing two-arg shape gets
    `(ctx, text)`. Detected from arity so old hooks keep working unchanged.
    """
    if _accepts_arg(create_message, 4):
        return create_message(ctx, text, session_id, request)
    if _accepts_arg(create_message, 3):
        return create_message(ctx, text, session_id)
    return create_message(ctx, text)


__all__ = []
