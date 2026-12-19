"""`RunConfig`: runtime settings for an `Application`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .budget import Budget
from .context import Context
from .events import Event
from .resources import ResourcesSpec, RuntimeResources


@dataclass
class RunConfig:
    """Runtime settings for `Application`.

    `Pipeline` owns the definition; this object owns resources and execution
    policy. All fields are optional and fall back to `Runtime` defaults.

    `resources` is either one app-wide `RuntimeResources` instance or a
    factory taking a `ResourceContext` (session id, typed request, optional
    tick). The factory is the per-turn/per-session scope; the instance it
    returns owns its providers and is closed after that scope. The app-wide
    instance is caller-owned unless `Application` created it itself.

    The turn strategy is derived from the pipeline (`StagedSchedule` when it
    declares stages, `ReactiveSchedule` otherwise); it is not a run setting.
    `Runtime.scheduler` remains the adaptive work-ordering policy.
    """

    resources: ResourcesSpec = None
    budget: Budget | None = None
    #: Stable scope for this application's traces (a workspace/tenant id).
    #: Empty keeps the historical behavior: runs are unscoped, or the scope
    #: comes from ``request["workspace_id"]``. Set it when several apps share
    #: one trace store and each one is a separate workspace.
    workspace_id: str = ""
    tracer: Any = None
    max_concurrency: int | None = None
    isolate_errors: bool | None = None
    on_agent_error: Callable[[Any, Event, BaseException], None] | None = None
    lifespan: Callable[[], AbstractAsyncContextManager[RuntimeResources]] | None = None
    traces: bool | str | Path | Any | None = None
    trace_sample: Any = None
    #: Export the finished trace in a background worker instead of awaiting the
    #: sink inside the turn (keeps DB/network trace writes off turn latency).
    #: Applies when the framework builds the `Tracer` from `traces=`; for a
    #: caller-supplied tracer pass `Tracer(..., background=True)` directly. Call
    #: `await tracer.flush()` / `aclose()` on shutdown (application/chat
    #: `aclose()` flushes automatically).
    trace_background: bool = False
    #: Drop pending events that no agent can ever consume after a completed
    #: turn (staged schedules leave them queued otherwise). The final save is
    #: updated when `session_save_policy="per_commit"`.
    drain_unmatched_events: bool = True
    #: Called once after the turn runner settles (before the final session
    #: save). A synchronous or async callback; use it for app-level cleanup
    #: instead of abusing `ChatReply`/`reply`.
    post_turn: Callable[[Context], Awaitable[None] | None] | None = None


__all__ = ["RunConfig"]
