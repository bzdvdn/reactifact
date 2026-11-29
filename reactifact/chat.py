"""reactifact.chat — the app-facing chat layer (sessions + turns + history).

A thin, transport-agnostic layer on top of the runtime: it owns sessions
(`SessionStore`), the wire-neutral turn loop ("create the user artifact, stream
status events, then the terminal reply") and history reconstruction. It knows
nothing about HTTP/SSE — the web adapter lives in `reactifact.web`.

Two levels of use:

- `ChatAssistant` — concrete, batteries-included for the canonical chat
  contract. Configure it with a `pipeline`/`bindings`, `user_message` and `reply`.
- `run_message` / `default_session_state` — building blocks, for apps whose
  loop or transport differs (bots, custom SSE, medic-lab-style steering).
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import uuid
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from .agent import Agent, Binding
from .agent.binding import normalize_bindings
from .artifacts import Artifact
from .budget import Budget
from .consume import Consume
from .context import Context
from .events import Event
from .invocation import Invocation
from .pipeline import RunConfig
from .request import reset_request, set_request
from .resources import RuntimeResources
from .runtime import Dispatcher, DispatchErrorHandler, Runtime
from .session import Session, SessionStore

if TYPE_CHECKING:
    from .contracts.report import ContractReport
    from .pipeline import CompiledPipeline, PipelineDefinition
    from .validate import ValidationReport

logger = logging.getLogger("reactifact.chat")


#: The three frame kinds of the canonical chat (start / progress / terminal).
ChatEventKind = Literal["session", "status", "message"]


def _invocation_storage_key(session_id: str, key: str) -> str:
    """A chat turn's idempotency key is scoped to its session."""
    return f"{session_id}:{key}" if session_id else key


class ChatConfigError(RuntimeError):
    """A static configuration error (bad agent/memory wiring), not a bad turn.

    `ChatAssistant.stream()` keeps degrading *transient* failures (store down,
    reply hook crash) to `fallback_reply`; a bad `ChatMemory`, agent list or
    resource factory is a deployment bug and is raised instead, so a web layer
    reports it once with the real message rather than showing a fake answer.
    """


class ChatEvent(BaseModel):
    """One frame of a chat turn, transport-neutral.

    `kind` is the wire contract of the canonical chat:
    ``session`` (start), ``status`` (progress announcement) or ``message``
    (terminal reply). It is a closed `Literal`, so the schema is
    introspectable (`ChatEvent.model_json_schema()`) and a typo is a type
    error, not a frame a client silently ignores. To *rename* these on the
    wire for a client that speaks a different vocabulary, configure
    `reactifact.web.create_chat_router(event_names=…)` — don't fork the
    router.
    """

    kind: ChatEventKind
    session_id: str = ""
    message: str = ""
    waiting: bool = False
    payload: dict[str, Any] = {}


# --- building blocks ------------------------------------------------------- #


def _fallback_payload(fallback_reply: str) -> dict[str, Any]:
    """The honest terminal payload when a turn crashed (§59)."""
    return {"reply": fallback_reply, "waiting": False, "error": True}


@dataclass(frozen=True)
class ChatReply:
    """A declarative terminal-reply projection for `Chat`/`ChatAssistant`.

    The common chat shape is "find the answer for this turn, render it, attach
    sources/metadata". `ChatReply` is that shape without a hand-written
    `reply(ctx, msg_id)` function:

        reply = ChatReply(
            Answer,
            render=lambda a: mask(a.text),
            extra=lambda artifact: {"sources": artifact.data.sources},
        )
        chat = Chat(..., reply=reply)

    `field` is the model field matched against the turn's message id (default:
    `query_id`). The latest matching artifact wins. `extra` receives the
    artifact, so it can attach ids, sources or domain metadata; `empty`
    overrides the honest fallback payload. A plain callable still works
    unchanged.
    """

    type: type[BaseModel]
    field: str = "query_id"
    render: Callable[[Any], str] | None = None
    extra: Callable[[Artifact[Any]], Mapping[str, Any]] | None = None
    empty: Mapping[str, Any] | None = None

    def build(self, context: Context, msg_id: str) -> dict[str, Any]:
        candidates = [
            artifact
            for artifact in context.list_artifacts(self.type)
            if getattr(artifact.data, self.field, None) == msg_id
        ]
        if not candidates:
            return dict(
                self.empty or {"reply": "No reply assembled.", "waiting": False}
            )
        artifact = max(candidates, key=lambda item: item.created_at)
        text = (
            self.render(artifact.data)
            if self.render is not None
            else str(getattr(artifact.data, "text", ""))
        )
        payload: dict[str, Any] = {"reply": text, "waiting": False}
        if self.extra is not None:
            payload.update(dict(self.extra(artifact)))
        return payload


async def run_message(
    runtime: Runtime,
    text: str,
    *,
    user_message: type[BaseModel],
    reply: Callable[[Context, str], dict[str, Any]] | ChatReply,
    session_id: str = "",
    create_message: Callable[..., str] | None = None,
    status_kinds: Sequence[str] = ("status",),
    fallback_reply: str = "No reply assembled.",
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    on_message: Callable[[str], None] | None = None,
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

    `status_kinds` selects which progress event kinds are forwarded as `status`
    frames (default: only `status`; e.g. tool-announcing demos also forward
    `agent`).

    Errors never escape: a failed runtime/reply degrades to the `fallback_reply`
    `message` event (logged via `reactifact.chat` logger) so a web layer never
    delivers a 500 mid-stream.
    """
    forwarded = set(status_kinds)
    ctx = runtime.context
    try:
        token = set_request(request) if request is not None else None
        try:
            if create_message is not None:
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
    except Exception:
        logger.exception("chat.run_message: failed to enter the turn")
        yield ChatEvent(
            kind="message",
            session_id=session_id,
            payload=_fallback_payload(fallback_reply),
        )
        return

    last: str | None = None
    try:
        async for event in runtime.astream(request=request, invocation=invocation):
            if event.kind not in forwarded:
                continue
            if event.message == last:
                continue
            last = event.message
            yield ChatEvent(kind="status", session_id=session_id, message=event.message)
    except Exception as exc:
        from .authz import AuthorizationError
        from .guardrails import GuardrailViolation
        from .quota import QuotaExceeded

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
                kind="message",
                session_id=session_id,
                payload={"reply": f"{prefix}: {exc}", "waiting": False},
            )
            return
        # The runtime crashed — the context may be half-applied. Skip the reply
        # hook (it could echo stale state) and degregate to the honest fallback.
        logger.exception("chat.run_message: runtime crashed inside the turn")
        yield ChatEvent(
            kind="message",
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
        kind="message",
        session_id=session_id,
        payload=payload or _fallback_payload(fallback_reply),
    )


def default_session_state(
    ctx: Context, *, user_message: type[BaseModel]
) -> dict[str, Any]:
    """Generic history: every artifact with a `text` field, in creation order.

    Artifacts of `user_message`'s type are marked `user`, everything else —
    `assistant`. Apps with richer reply payloads pass their own hook.
    """
    messages: list[dict[str, Any]] = []
    # Insertion order is the true creation order. Do not sort by `created_at`:
    # append-only session replay reconstructs committed artifacts at load time,
    # so their timestamps are newer than the working-tree user messages and a
    # timestamp sort would push all user turns to the front.
    for artifact in ctx.list_artifacts():
        data = artifact.data
        text = getattr(data, "text", None)
        if not isinstance(text, str):
            continue
        role = "user" if isinstance(data, user_message) else "assistant"
        messages.append(
            {
                "role": role,
                "text": text,
                "at": artifact.created_at.isoformat(),
            }
        )
    pending = ctx.latest_pending_question()
    if pending is not None:
        data = pending.data
        messages.append(
            {
                "role": "assistant",
                "text": data.question,
                "waiting": True,
                "question": {
                    "id": pending.id,
                    "kind": data.kind,
                    "question": data.question,
                    "schema": data.resolution_schema,
                    "notes": dict(data.notes),
                },
                "at": pending.created_at.isoformat(),
            }
        )
    return {"messages": messages}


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
    """Like `_resolve`, but passes `session_id` (and optionally `request`) when
    the factory declares the extra parameters — the per-request resource shape
    (`resources=lambda session_id, request: build_resources(...)`) alongside
    the pre-existing one-arg (`resources=lambda session_id: ...`) and zero-arg
    forms, which keep working unchanged. `ChatAssistant` already knows the
    session and turn request at this point; a factory can opt into either.
    """
    if not callable(value):
        return value
    if _accepts_arg(value, 2):
        return value(session_id, request or {})
    return value(session_id) if _accepts_arg(value, 1) else value()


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


# --- the canonical chat assistant ----------------------------------------- #


def _digest_build(
    summary_type: type[BaseModel], build: Callable[[str], BaseModel] | None
) -> Callable[[str], BaseModel]:
    """How `ChatMemory` turns digest text into the `summary_type` artifact.

    Uses the explicit `build` when given, else `summary_type(text=…)` if the
    model has a `text` field — otherwise it's a configuration error.
    """
    if build is not None:
        return build
    if "text" not in set(getattr(summary_type, "model_fields", {})):
        raise ValueError(
            f"{summary_type.__name__} has no `text` field; pass "
            "ChatMemory.build_summary"
        )

    def _build(text: str) -> BaseModel:
        return summary_type(text=text)

    return _build


@dataclass
class ChatMemory:
    """Bounded multi-turn memory policy for `ChatAssistant` (optional).

    Each field is independent; set at least one.

    - `keep`: raw `message_type` artifacts beyond the last N are pruned
      (`WindowPruner`).
    - `summarize` + `summary_type`: instead of dropping the pruned messages,
      fold them into one growing digest (`RollingDigestSummarizer`) — the
      callback is `(ctx, previous_digest_text, stale_artifacts) -> str | None`.
      `build_summary` builds the digest artifact from that text; it defaults to
      `summary_type(text=…)` when the model has a `text` field.
    - `compact_commits`: after each turn, `Context.compact(keep_commits=…)`
      bounds the commit log (the history, not the working artifacts). This is
      the safe choice when messages are correlated/typed rather than a plain
      role/text log (e.g. a `query_id`-linked user/assistant pair): it never
      removes an artifact, so it can't desync the transcript.

    `message_type` (needed for `keep`/`summarize`) is any model with
    `role`/`text`; for compaction-only it isn't needed at all, so
    `ChatMemory(compact_commits=…)` is a complete policy on its own.

    `message_types` (or a sequence passed as `message_type`) bounds a
    heterogeneous conversation — the natural `UserQuery`/`Answer` pair, or a
    marker base like `ChatMessage` whose concrete types inherit from it. The
    memory agent wakes on every listed type (and, for a marker base, on its
    subclasses), so one window covers the whole thread.
    """

    message_type: type[BaseModel] | Sequence[type[BaseModel]] | None = None
    message_types: Sequence[type[BaseModel]] | None = None
    keep: int | None = None
    summarize: Callable[[Context, str, list[Any]], Awaitable[str | None]] | None = None
    summary_type: type[BaseModel] | None = None
    build_summary: Callable[[str], BaseModel] | None = None
    digest_id: str = "digest"
    compact_commits: int | None = None

    def __post_init__(self) -> None:
        """Validate the policy at construction, not on the first chat turn."""
        if self.message_type is not None and self.message_types is not None:
            raise ValueError(
                "ChatMemory: pass message_type= or message_types=, not both"
            )
        if self.keep is not None and self.keep < 0:
            raise ValueError("ChatMemory.keep must be >= 0")
        if self.compact_commits is not None and self.compact_commits < 1:
            raise ValueError("ChatMemory.compact_commits must be >= 1")
        if not self.digest_id:
            raise ValueError("ChatMemory.digest_id must be a non-empty string")
        message_types = self.resolved_message_types()
        if self.summarize is not None:
            if self.summary_type is None:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            if not message_types:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            _digest_build(self.summary_type, self.build_summary)
        elif self.keep is not None:
            if not message_types:
                raise ValueError("ChatMemory.keep needs message_type")
        elif self.summary_type is not None or self.build_summary is not None:
            raise ValueError("ChatMemory.summary_type/build_summary require summarize=")

    @classmethod
    def from_transcript(cls, transcript: Any, **kwargs: Any) -> ChatMemory:
        """Builds a policy bound to every type in a `Transcript`.

        `ChatMemory.from_transcript(transcript, keep=..., summarize=...,
        summary_type=...)` removes the hand-maintained `message_type=`
        duplication; `Transcript.types` is the source of truth.
        """
        return cls(message_types=tuple(transcript.types), **kwargs)

    def resolved_message_types(self) -> tuple[type[BaseModel], ...]:
        """The message types to bound, normalized from the two fields."""
        if self.message_types is not None:
            types = tuple(self.message_types)
        elif self.message_type is None:
            return ()
        elif isinstance(self.message_type, type):
            types = (self.message_type,)
        else:
            types = tuple(self.message_type)
        if not types:
            raise ValueError("message_type must name at least one artifact type")
        return types


class ChatAssistant:
    """Session-persisted chat over the runtime, for the canonical contract.

    Configure with a `pipeline` or explicit `bindings`; the assistant owns
    sessions, the turn loop and history. `resources=` accepts a value or a
    callable (resolved per request, so a fresh `RuntimeResources` can replace
    providers).

    A callable `resources=` is assumed to build a fresh, turn-scoped
    `RuntimeResources` each call (e.g. `resources=lambda: build_resources()`)
    — `stream()` closes it (`RuntimeResources.aclose()`) after every turn, so
    its provider's HTTP client doesn't leak. Pass a plain `RuntimeResources`
    instance instead when you want one shared, long-lived provider across
    turns/sessions — that instance is never closed automatically; close it
    yourself at real shutdown. It is safe to share: the runtime installs
    per-turn budget/tracing wrappers on a shallow copy, so concurrent turns do
    not mutate the shared instance.

    `session_save_policy=` passes straight through to `Runtime` — `"per_turn"`
    trades finer crash-resilience granularity (a save at every generation
    boundary, the default) for one `session.save()` per turn, worthwhile once a
    multi-stage pipeline routinely produces several generations per turn (see
    `Runtime.__init__`'s own docstring for the trade-off).

    `dispatcher=` (and `on_dispatch_error=`) also passes straight through to
    `Runtime`: give an agent that uses `outbox.act(...)` a way to actually send
    its outbound side effects from a chat turn, with the same once-per-stable-id
    delivery `Runtime(dispatcher=...)` provides. Without it, a chat turn that
    records a `PendingAction` leaves it `pending` (the runtime warns) for someone
    to drain later.

    `resources=`/`create_message=` may optionally take the current turn's
    `session_id` — `resources=lambda session_id: build_resources(session_id)`
    (e.g. to attach an authenticated user looked up from the session) and
    `create_message=lambda ctx, text, session_id: ...` — detected from each
    callable's own arity, so the pre-existing zero/two-arg shapes keep
    working unchanged. Without this, per-request data (who's asking, not
    just what they asked) has no way into a turn short of a contextvar/
    side-channel set by the caller before `stream()`/`invoke()` — `resources=`
    and `create_message=` were otherwise the only two hooks in this class
    that never saw it.

    `config=RunConfig(...)` carries the runtime settings (`llm`, `budget`,
    `max_concurrency`, `tracer`, `isolate_errors`, `on_agent_error`) exactly
    like `Chat`/`CompiledPipeline`; a static `resources` instance can come from
    config too, while a per-turn `resources=` factory stays a direct hook. The
    direct keyword arguments remain for older call sites but cannot be mixed
    with `config=`; `Chat` itself always passes a `RunConfig`.

    Base usage:

        assistant = ChatAssistant(
            store=store,
            pipeline=PIPELINE,
            user_message=UserQuery,
            reply=knowledge_reply,
            resources=lambda: build_resources(),
            config=RunConfig(budget=Budget(max_runs=50)),
        )
        async for ev in assistant.stream("hello", session_id="s1"):
            ...
    """

    def __init__(
        self,
        *,
        store: SessionStore,
        pipeline: PipelineDefinition | None = None,
        bindings: Sequence[Binding] | None = None,
        user_message: type[BaseModel] | None = None,
        reply: Callable[[Context, str], dict[str, Any]] | ChatReply,
        session_state: Callable[[Context], dict[str, Any]] | None = None,
        config: RunConfig | None = None,
        resources: RuntimeResources | Callable[..., RuntimeResources] | None = None,
        budget: Budget | None = None,
        max_concurrency: int | None = None,
        tracer: Any = None,
        create_message: Callable[..., str] | None = None,
        status_kinds: Sequence[str] = ("status",),
        fallback_reply: str = "No reply assembled.",
        isolate_errors: bool | None = None,
        on_agent_error: Callable[[Agent, Event, BaseException], None] | None = None,
        session_save_policy: Literal["per_commit", "per_turn"] = "per_commit",
        memory: ChatMemory | None = None,
        dispatcher: Dispatcher | None = None,
        on_dispatch_error: DispatchErrorHandler | None = None,
        turn_schedule: Any = None,
    ):
        if config is not None:
            direct = {
                "budget": budget,
                "max_concurrency": max_concurrency,
                "tracer": tracer,
                "isolate_errors": isolate_errors,
                "on_agent_error": on_agent_error,
            }
            conflicts = [name for name, value in direct.items() if value is not None]
            if conflicts:
                raise TypeError(
                    "ChatAssistant: pass runtime settings via config= or as "
                    f"direct arguments, not both ({', '.join(conflicts)})"
                )
            base = config
        else:
            base = RunConfig(
                budget=budget,
                max_concurrency=max_concurrency,
                tracer=tracer,
                isolate_errors=isolate_errors or False,
                on_agent_error=on_agent_error,
            )
        if base.traces or base.trace_sample is not None or base.lifespan is not None:
            raise ValueError(
                "ChatAssistant does not manage trace stores or lifespans; "
                "pass a tracer= via config, or use Chat"
            )
        if resources is not None and base.resources is not None:
            raise TypeError(
                "ChatAssistant: pass resources= or config.resources=, not both"
            )
        resources = resources if resources is not None else base.resources
        if callable(resources):
            if base.llm is not None:
                raise TypeError(
                    "ChatAssistant: config.llm cannot be combined with a per-turn "
                    "resources= factory; set llm on the RuntimeResources the "
                    "factory returns"
                )
        elif base.llm is not None:
            if resources is None:
                resources = RuntimeResources(llm=base.llm)
            else:
                resources = copy.copy(resources)
                resources.llm = base.llm
        if pipeline is not None:
            from .pipeline import CompiledPipeline

            if isinstance(pipeline, CompiledPipeline):
                raise TypeError(
                    "ChatAssistant takes a Pipeline; use Chat(pipeline=app) "
                    "to inherit the app's config, tracer and overrides"
                )
        provided = [value for value in (pipeline, bindings) if value is not None]
        if len(provided) > 1:
            raise ValueError("Pass only one of pipeline= or bindings=")
        if pipeline is not None:
            resolved_bindings = list(pipeline.bindings)
            if user_message is None:
                user_message = pipeline.seed_type
            if turn_schedule is None:
                turn_schedule = pipeline.turn_schedule
        elif bindings is not None:
            resolved_bindings = list(bindings)
        else:
            raise TypeError("ChatAssistant requires pipeline= or bindings=")
        if user_message is None:
            raise TypeError(
                "ChatAssistant requires user_message= or pipeline.seed_type"
            )
        self.store = store
        self._config = base
        self._bindings = resolved_bindings
        self._user_message = user_message
        self._reply = reply
        self._session_state = session_state
        self._resources = resources
        self._budget = base.budget
        self._max_concurrency = base.max_concurrency
        self._tracer = base.tracer
        self._create_message = create_message
        self._status_kinds = tuple(status_kinds)
        self._fallback_reply = fallback_reply
        self._isolate_errors = bool(base.isolate_errors)
        self._on_agent_error = base.on_agent_error
        self._session_save_policy: Literal["per_commit", "per_turn"] = (
            session_save_policy
        )
        self._memory = memory
        self._turn_schedule = turn_schedule
        self._dispatcher = dispatcher
        self._on_dispatch_error = on_dispatch_error
        # Serializes concurrent turns on the *same* session_id (a double
        # submit, a client retry): without this, two overlapping stream()
        # calls both load the same starting state and the later save() wins,
        # silently dropping the other turn (§59: no silent data loss).
        # Different session_ids never block each other. Entries are removed
        # once uncontended (`_lock_refs` hits 0) so this stays bounded by
        # concurrently-active sessions, not by every session_id ever seen —
        # see `_locked_session`.
        self._locks_guard = asyncio.Lock()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._lock_refs: dict[str, int] = {}

    @asynccontextmanager
    async def _locked_session(self, session_id: str) -> AsyncGenerator[None, None]:
        """Mutual exclusion per `session_id` for the turn's duration (§59).

        The lock is created on first use and dropped once nothing holds it
        (`_lock_refs` hits 0) — sized by concurrently-active sessions, not
        every session_id ever seen, so a long-lived server doesn't grow this
        dict without bound.
        """
        async with self._locks_guard:
            lock = self._session_locks.setdefault(session_id, asyncio.Lock())
            self._lock_refs[session_id] = self._lock_refs.get(session_id, 0) + 1
        async with lock:
            try:
                yield
            finally:
                async with self._locks_guard:
                    self._lock_refs[session_id] -= 1
                    if self._lock_refs[session_id] <= 0:
                        self._lock_refs.pop(session_id, None)
                        self._session_locks.pop(session_id, None)

    async def _open(
        self,
        session_id: str,
        request: Mapping[str, Any] | None = None,
        *,
        build_resources: bool = True,
    ) -> Session:
        resources: RuntimeResources | None = None
        if build_resources:
            resources = _resolve_with_session(self._resources, session_id, request)
        elif not callable(self._resources):
            # A shared instance is harmless to attach; a per-turn factory is
            # deliberately not invoked for a read-only open (history()).
            resources = self._resources
        try:
            return await self.store.open(session_id, resources=resources)
        except Exception:
            # A callable `resources=` built a fresh per-turn instance; if the
            # store fails to open the session nothing else will close it.
            if build_resources and callable(self._resources) and resources is not None:
                with suppress(Exception):
                    await resources.aclose()
            raise

    def memory_bindings(self) -> list[Binding]:
        """The bounded-memory agent implied by `memory=`, or none."""
        memory = self._memory
        if memory is None:
            return []
        from .recipes.memory import RollingDigestSummarizer, WindowPruner

        produce: Any
        if memory.summarize is not None:
            if memory.summary_type is None:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            message_types = memory.resolved_message_types()
            if not message_types:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            # `keep` is the raw window the caller wants; the summarizer's
            # default trigger (12) must not undercut a larger window or it
            # rejects the configuration with "trigger must be >= window".
            window = memory.keep if memory.keep is not None else 8
            produce = RollingDigestSummarizer(
                message_type=message_types,
                artifact_type=memory.summary_type,
                summarize=memory.summarize,
                build=_digest_build(memory.summary_type, memory.build_summary),
                window=window,
                trigger=max(12, window),
                digest_id=memory.digest_id,
            )
        elif memory.keep is not None:
            message_types = memory.resolved_message_types()
            if not message_types:
                raise ValueError("ChatMemory.keep needs message_type")
            produce = WindowPruner(message_types, keep=memory.keep)
        else:
            return []  # compaction-only: no message-level memory agent
        return [
            Binding(
                Agent("memory", steps=[produce]),
                consumes=[Consume.by_base(t) for t in message_types],
            )
        ]

    @property
    def budget(self) -> Budget | None:
        return self._budget

    @property
    def resources(self) -> Any:
        return self._resources

    @property
    def turn_schedule(self) -> Any:
        return self._turn_schedule

    @property
    def memory(self) -> ChatMemory | None:
        return self._memory

    def _build_runtime(self, session: Session) -> Runtime:
        return Runtime(
            session.context,
            bindings=[*self._bindings, *self.memory_bindings()],
            session=session,
            budget=self._budget,
            max_concurrency=self._max_concurrency,
            tracer=_resolve(self._tracer),
            isolate_errors=self._isolate_errors,
            on_agent_error=self._on_agent_error,
            session_save_policy=self._session_save_policy,
            dispatcher=self._dispatcher,
            on_dispatch_error=self._on_dispatch_error,
            turn_schedule=self._turn_schedule,
        )

    def _reply_payload(self, context: Context, message_id: str) -> dict[str, Any]:
        payload = (
            self._reply.build(context, message_id)
            if isinstance(self._reply, ChatReply)
            else self._reply(context, message_id)
        )
        return payload or _fallback_payload(self._fallback_reply)

    async def _replay_invocation(
        self,
        session_id: str,
        request: Mapping[str, Any] | None,
        record: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        message_id = record.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            return None
        try:
            session = await self._open(session_id, request, build_resources=False)
            return self._reply_payload(session.context, message_id)
        except Exception:
            logger.exception(
                "chat.ChatAssistant: invocation replay failed for %r", session_id
            )
            return _fallback_payload(self._fallback_reply)

    async def stream(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> AsyncIterator[ChatEvent]:
        """Stream one turn: ``session`` → ``status``… → ``message``.

        Never raises for app-level failures: session open / runtime crash /
        reply hook all degrade to the fallback `message` and are logged via the
        `reactifact.chat` logger, so a web layer never delivers a 500 mid-stream.

        **Cancellation contract:** closing/`aclose()`-ing the returned generator
        (what a dropped SSE client does to the server's streaming task) cancels
        the in-flight turn — the `CancelledError` unwinds through `run_message`
        to `Runtime.astream`, whose `finally` cancels the runner task, so a slow
        agent or LLM call is stopped rather than left burning tokens. `stream`
        still saves the session in its own `finally` first.

        Turns on the same `session_id` are serialized (`_locked_session`): a
        second concurrent call for the same session waits for the first to
        finish instead of racing it to `session.save()` (§59 — no silent lost
        update). Different `session_id`s never block each other. This only
        covers calls made through this `ChatAssistant` instance — the
        lower-level `run_message` building block has no such guarantee, by
        design (see the module docstring).
        """
        async with self._locked_session(session_id):
            inv = invocation
            invocation_id = inv.id if inv is not None else ""
            key = inv.idempotency_key if inv is not None else None
            claim_id = uuid.uuid4().hex if key is not None else ""
            storage_key = (
                _invocation_storage_key(session_id, key) if key is not None else None
            )
            if key is not None and storage_key is not None:
                assert inv is not None
                record = await self.store.get_invocation(storage_key)
                if record is not None:
                    status = record.get("status")
                    if status == "done":
                        payload = await self._replay_invocation(
                            session_id, request, record
                        )
                        if payload is not None:
                            self.store.observe(
                                "replayed", key=storage_key, session_id=session_id
                            )
                            yield ChatEvent(kind="session", session_id=session_id)
                            yield ChatEvent(
                                kind="message",
                                session_id=session_id,
                                payload=payload,
                            )
                            return
                    if status != "running":
                        # failed, or a completed record whose replay could not
                        # produce a payload: start a fresh attempt.
                        await self.store.delete_invocation(storage_key)
                claimed, existing = await self.store.claim_invocation(
                    storage_key,
                    {
                        "status": "running",
                        "invocation_id": invocation_id,
                        "session_id": session_id,
                        "claim_id": claim_id,
                    },
                )
                if not claimed:
                    status = existing.get("status") if existing else None
                    if status == "done" and existing is not None:
                        payload = await self._replay_invocation(
                            session_id, request, existing
                        )
                        if payload is not None:
                            self.store.observe(
                                "replayed", key=storage_key, session_id=session_id
                            )
                            yield ChatEvent(kind="session", session_id=session_id)
                            yield ChatEvent(
                                kind="message",
                                session_id=session_id,
                                payload=payload,
                            )
                            return
                    raise ChatConfigError(f"invocation {key!r} is already running")
            session: Session | None = None
            completed = False
            try:
                session = await self._open(session_id, request)
                runtime = self._build_runtime(session)
            except (ChatConfigError, ValueError, TypeError) as exc:
                logger.exception(
                    "chat.ChatAssistant: configuration error for session %r",
                    session_id,
                )
                if session is not None and callable(self._resources):
                    with suppress(Exception):
                        await session.context.resources.aclose()
                if storage_key is not None:
                    await self.store.finish_invocation(
                        storage_key,
                        {"status": "failed", "invocation_id": invocation_id},
                        claim_id=claim_id,
                    )
                raise ChatConfigError(
                    f"chat configuration for session {session_id!r}: {exc}"
                ) from exc
            except Exception:
                logger.exception(
                    "chat.ChatAssistant: failed to open session %r", session_id
                )
                # If the session did open but building the runtime failed, its
                # per-turn resources still need closing (a callable `resources=`
                # is never referenced again).
                if session is not None and callable(self._resources):
                    with suppress(Exception):
                        await session.context.resources.aclose()
                if storage_key is not None:
                    await self.store.finish_invocation(
                        storage_key,
                        {"status": "failed", "invocation_id": invocation_id},
                        claim_id=claim_id,
                    )
                yield ChatEvent(
                    kind="message",
                    session_id=session_id,
                    payload=_fallback_payload(self._fallback_reply),
                )
                return
            yield ChatEvent(kind="session", session_id=session_id)
            message_ids: list[str] = []
            try:
                async for event in run_message(
                    runtime,
                    text,
                    user_message=self._user_message,
                    reply=self._reply,
                    create_message=self._create_message,
                    status_kinds=self._status_kinds,
                    fallback_reply=self._fallback_reply,
                    session_id=session_id,
                    request=request,
                    invocation=inv,
                    on_message=message_ids.append,
                ):
                    if event.kind == "message" and storage_key is not None:
                        payload = event.payload or {}
                        if payload.get("error") is True or not message_ids:
                            await self.store.finish_invocation(
                                storage_key,
                                {
                                    "status": "failed",
                                    "invocation_id": invocation_id,
                                },
                                claim_id=claim_id,
                            )
                        else:
                            completed = True
                            await self.store.finish_invocation(
                                storage_key,
                                {
                                    "status": "done",
                                    "invocation_id": invocation_id,
                                    "session_id": session_id,
                                    "message_id": message_ids[-1],
                                },
                                claim_id=claim_id,
                            )
                    yield event
            finally:
                try:
                    memory = self._memory
                    if memory is not None and memory.compact_commits is not None:
                        session.context.compact(keep_commits=memory.compact_commits)
                    await session.save()  # persist the conversation after the turn
                except Exception:
                    logger.exception(
                        "chat.ChatAssistant: failed to save session %r", session_id
                    )
                if storage_key is not None and not completed:
                    # A cancelled/aborted turn must be retryable.
                    record = await self.store.get_invocation(storage_key)
                    if record is None or record.get("status") != "done":
                        await self.store.finish_invocation(
                            storage_key,
                            {"status": "failed", "invocation_id": invocation_id},
                            claim_id=claim_id,
                        )
                if callable(self._resources):
                    # A callable `resources=` builds a fresh RuntimeResources (and
                    # typically a fresh provider + HTTP client) on every turn —
                    # nothing else will ever reference this instance again, so
                    # it's this turn's job to close it. A shared instance passed
                    # directly is not touched here: it must outlive this turn.
                    try:
                        await session.context.resources.aclose()
                    except Exception:
                        logger.exception(
                            "chat.ChatAssistant: failed to close per-turn resources %r",
                            session_id,
                        )

    async def invoke(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> dict[str, Any]:
        """Run one turn and return the terminal reply (aggregated stream)."""
        message: dict[str, Any] = {}
        async for event in self.stream(
            text, session_id=session_id, request=request, invocation=invocation
        ):
            if event.kind == "message":
                message = dict(event.payload) or {"reply": self._fallback_reply}
        return message

    async def history(self, session_id: str = "") -> dict[str, Any]:
        """Reconstruct the chat thread of a persisted session.

        Read-only: a per-turn `resources=` factory is not invoked (no provider
        or user scope is built just to read artifacts). A shared
        `RuntimeResources` instance is attached as usual, so a custom
        `session_state` can still read it.
        """
        try:
            session = await self._open(session_id, build_resources=False)
        except Exception:
            logger.exception("chat.ChatAssistant: history open failed %r", session_id)
            return {"messages": []}
        if not session.loaded:
            return {"messages": []}
        if self._session_state is not None:
            return self._session_state(session.context)
        return default_session_state(session.context, user_message=self._user_message)

    def reply_fallback(self) -> dict[str, Any]:
        """The honest terminal payload when nothing was assembled (§59)."""
        return {"reply": self._fallback_reply, "waiting": False}


class Chat:
    """A typed, low-ceremony facade over `ChatAssistant`.

    Open it as `app.chat(...)` from a compiled app (`app = pipeline.compile()`);
    `Chat(pipeline=...)` is the explicit form and accepts a `Pipeline` or
    `CompiledPipeline`. The pipeline supplies the user-message/answer types;
    `seed_factory`/`per_turn` cover app-specific hooks (a category, a vault).
    `config=RunConfig(...)` supplies the same run settings as `CompiledPipeline`
    (resources, tracing, budget, concurrency, lifespan); a compiled app also
    contributes its validation and (unless `config=` overrides it) its tracer
    and trace store. `trace_store=` borrows an existing store (for example the
    compiled app's) and never closes it. A raw `Pipeline` validates by default;
    `resource_types=` covers typed resources from a callable `resources=`
    factory. `answer()` returns the typed `answer_type` instead of the transport
    payload.
    """

    def __init__(
        self,
        pipeline: PipelineDefinition | CompiledPipeline,
        *,
        config: RunConfig | None = None,
        validate: bool = True,
        resource_types: Sequence[type] = (),
        store: SessionStore | str | Path | None = None,
        trace_store: Any | None = None,
        seed_factory: Callable[[str, str, Mapping[str, Any]], BaseModel] | None = None,
        reply: Callable[[Context, str], dict[str, Any]] | ChatReply | None = None,
        session_state: Callable[[Context], dict[str, Any]] | None = None,
        resources: RuntimeResources | Callable[..., RuntimeResources] | None = None,
        memory: ChatMemory | None = None,
        session_save_policy: Literal["per_commit", "per_turn"] = "per_commit",
        status_kinds: Sequence[str] = ("status",),
        fallback_reply: str = "No reply assembled.",
        per_turn: Callable[
            [str, str, Mapping[str, Any]], AbstractAsyncContextManager[Any]
        ]
        | None = None,
        create_message: Callable[..., str] | None = None,
        resume_pending: bool = False,
        dispatcher: Dispatcher | None = None,
        on_dispatch_error: DispatchErrorHandler | None = None,
    ):
        base = config or RunConfig()
        validation: ValidationReport | None = None
        app_trace_store: Any = None
        app_tracer: Any = None
        inherited_app_config = False
        app_overrides: Mapping[type[Any], Any] = {}
        from .pipeline import CompiledPipeline

        if isinstance(pipeline, CompiledPipeline):
            app = pipeline
            app_overrides = app.overrides
            if config is None:
                config = app.config
                base = config or RunConfig()
                inherited_app_config = True
                app_trace_store = app.trace_store
                app_tracer = app.tracer
            validation = app.validation
            pipeline = app.pipeline
        bindings = pipeline.bindings
        seed_type = pipeline.seed_type
        seed_field = pipeline.seed_field
        answer_type = pipeline.answer_type
        # A pipeline contributes structure and seed/answer models; its
        # runtime settings live in CompiledPipeline/RunConfig.
        if validation is None and validate:
            validation_seeds: list[type | str] = [*resource_types]
            candidate = resources if resources is not None else base.resources
            if isinstance(candidate, RuntimeResources):
                if app_overrides:
                    candidate = candidate.with_overrides(app_overrides)
                validation_seeds.extend(candidate.registered_types)
            if seed_type is not None:
                validation_seeds.append(seed_type)
            validation = pipeline.validate(
                extra_seed_types=validation_seeds,
                budget=base.budget,
            )
            validation.raise_for_errors()
        pipeline_schedule = pipeline.turn_schedule
        # Runtime settings come from RunConfig; only the per-turn resources
        # hook stays a direct constructor argument.
        resources = resources if resources is not None else base.resources
        llm = base.llm
        budget = base.budget
        max_concurrency = base.max_concurrency
        tracer = base.tracer
        trace_sample = base.trace_sample
        lifespan = base.lifespan
        on_agent_error = base.on_agent_error
        selected_traces = base.traces
        isolate_errors = base.isolate_errors or False
        if seed_type is None:
            raise TypeError("Chat requires a pipeline with seed_type=...")
        if callable(resources):
            if llm is not None:
                raise TypeError(
                    "Chat: config.llm cannot be combined with a per-turn resources= "
                    "factory; set llm on the RuntimeResources the factory returns"
                )
        elif llm is not None:
            if resources is None:
                resources = RuntimeResources(llm=llm)
            else:
                # An explicit `llm=` wins over the pipeline's default resources.
                resources = copy.copy(resources)
                resources.llm = llm
        elif resources is None:
            resources = RuntimeResources(llm=llm)
        if app_overrides:
            if callable(resources):
                factory = resources

                @wraps(factory)
                def resources(*args: Any, **kwargs: Any) -> RuntimeResources:
                    return factory(*args, **kwargs).with_overrides(app_overrides)

            else:
                resources = (resources or RuntimeResources()).with_overrides(
                    app_overrides
                )
        self.steps = pipeline.steps
        self.agents = pipeline.agents
        self.bindings = list(bindings)
        self.pipeline = pipeline
        self.config = config
        self.validation = validation
        self.seed_type = seed_type
        self.seed_field = seed_field
        self.answer_type = answer_type
        self.resource_types = tuple(resource_types)
        self.per_turn = per_turn
        self._seed_factory = seed_factory
        self.resources = resources
        self.trace_sample = trace_sample
        self.trace_store: Any = None
        self._owns_trace_store = True
        if trace_store is not None:
            # A caller-supplied store is borrowed: `close()` leaves it open.
            self.trace_store = trace_store
            self._owns_trace_store = False
            if tracer is None and selected_traces:
                from .tracing import Tracer

                tracer = Tracer(store=trace_store, sample=trace_sample)
        elif inherited_app_config and app_trace_store is not None:
            self.trace_store = app_trace_store
            self._owns_trace_store = False
        elif selected_traces:
            from .tracing import TraceStore

            self.trace_store = (
                TraceStore(str(selected_traces))
                if isinstance(selected_traces, (str, Path))
                else selected_traces
                if not isinstance(selected_traces, bool)
                else TraceStore(":memory:")
            )
            if tracer is None:
                from .tracing import Tracer

                tracer = Tracer(store=self.trace_store, sample=trace_sample)
        if inherited_app_config and tracer is None and app_tracer is not None:
            tracer = app_tracer
        self.tracer = tracer
        self.lifespan = lifespan
        self._lifespan_cm: AbstractAsyncContextManager[RuntimeResources] | None = None
        self.resume_pending = resume_pending
        create = create_message or (
            self._resume_or_create if resume_pending else self._create_message
        )
        self.assistant = ChatAssistant(
            bindings=self.bindings,
            store=_as_store(store),
            user_message=seed_type,
            reply=reply or self._default_reply,
            session_state=session_state,
            resources=resources,
            config=RunConfig(
                budget=budget,
                max_concurrency=max_concurrency,
                tracer=tracer,
                isolate_errors=isolate_errors,
                on_agent_error=on_agent_error,
            ),
            turn_schedule=pipeline_schedule,
            create_message=create,
            status_kinds=status_kinds,
            fallback_reply=fallback_reply,
            session_save_policy=session_save_policy,
            memory=memory,
            dispatcher=dispatcher,
            on_dispatch_error=on_dispatch_error,
        )

    def _seed(
        self, text: str, session_id: str, request: Mapping[str, Any]
    ) -> BaseModel:
        if self._seed_factory is not None:
            return self._seed_factory(text, session_id, request)
        fields = getattr(self.seed_type, "model_fields", {})
        kwargs: dict[str, Any] = {self.seed_field: text}
        if "session_id" in fields:
            kwargs["session_id"] = session_id
        return self.seed_type(**kwargs)

    def _create_message(
        self,
        context: Context,
        text: str,
        session_id: str = "",
        request: Mapping[str, Any] | None = None,
    ) -> str:
        return context.create(self._seed(text, session_id, request or {})).id

    def _resume_or_create(
        self,
        context: Context,
        text: str,
        session_id: str = "",
        request: Mapping[str, Any] | None = None,
    ) -> str:
        """A pending question turns the next user message into its answer."""
        pending = context.latest_pending_question()
        if pending is not None:
            context.resume(pending.id, text)
            return pending.id
        return self._create_message(context, text, session_id, request)

    def _default_reply(self, context: Context, _msg_id: str) -> dict[str, Any]:
        pending = context.latest_pending_question()
        if pending is not None:
            question = pending.data
            return {
                "reply": question.question,
                "waiting": True,
                "question": {
                    "id": pending.id,
                    "kind": question.kind,
                    "question": question.question,
                    "schema": question.resolution_schema,
                    "notes": dict(question.notes),
                },
            }
        artifact = None
        if self.answer_type is not None:
            artifact = context.latest(self.answer_type)
        if artifact is None:
            for candidate in reversed(context.list_artifacts()):
                if not isinstance(candidate.data, self.seed_type):
                    artifact = candidate
                    break
        if artifact is None:
            return {"reply": self.assistant._fallback_reply, "waiting": False}
        data = artifact.data
        payload: dict[str, Any] = {
            "reply": str(getattr(data, "text", "")),
            "waiting": False,
        }
        sources = getattr(data, "sources", None)
        if sources is not None:
            payload["sources"] = list(sources)
        payload["answer"] = data.model_dump(mode="json")
        return payload

    async def __aenter__(self) -> Chat:
        if self.lifespan is not None:
            self._lifespan_cm = self.lifespan()
            self.resources = await self._lifespan_cm.__aenter__()
            self.assistant._resources = self.resources
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._lifespan_cm is not None:
            await self._lifespan_cm.__aexit__(exc_type, exc, tb)
            self._lifespan_cm = None

    def _check_lifespan(self) -> None:
        if self.lifespan is not None and self._lifespan_cm is None:
            raise RuntimeError(
                "this Chat has a lifespan; use `async with chat:` and "
                "`await chat.invoke(...)`"
            )

    def close(self) -> None:
        """Close the trace store this Chat opened (a compiled app's store is shared)."""
        if (
            self._owns_trace_store
            and self.trace_store is not None
            and hasattr(self.trace_store, "close")
        ):
            self.trace_store.close()

    async def stream(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> AsyncIterator[ChatEvent]:
        self._check_lifespan()
        if self.per_turn is None:
            async for event in self.assistant.stream(
                text,
                session_id=session_id,
                request=request,
                invocation=invocation,
            ):
                yield event
            return
        async with self.per_turn(text, session_id, request or {}):
            async for event in self.assistant.stream(
                text,
                session_id=session_id,
                request=request,
                invocation=invocation,
            ):
                yield event

    async def invoke(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        async for event in self.stream(
            text, session_id=session_id, request=request, invocation=invocation
        ):
            if event.kind == "message":
                payload = dict(event.payload)
        return payload

    async def answer(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
    ) -> BaseModel:
        """Run one turn and return the `answer_type` artifact's model.

        `invoke()` stays the transport-shaped dict; `answer()` is the typed
        version for application code. It requires `answer_type=...` on the
        `Chat`.
        """
        if self.answer_type is None:
            raise TypeError("Chat.answer requires answer_type=...")
        payload = await self.invoke(text, session_id=session_id, request=request)
        raw = payload.get("answer")
        if isinstance(raw, Mapping):
            return self.answer_type.model_validate(raw)
        session = await self.assistant._open(session_id)
        artifact = session.context.latest(self.answer_type)
        if artifact is None:
            raise LookupError(
                f"Chat.answer: no {self.answer_type.__name__} in session {session_id!r}"
            )
        return artifact.data

    async def history(self, session_id: str = "") -> dict[str, Any]:
        self._check_lifespan()
        return await self.assistant.history(session_id=session_id)

    @property
    def memory_bindings(self) -> list[Binding]:
        """The Chat-owned memory bindings (empty when `memory=` is unset)."""
        return self.assistant.memory_bindings()

    def effective_bindings(self, *, with_memory: bool = True) -> list[Binding]:
        """The bindings that actually run, optionally including Chat memory."""
        bindings = list(self.bindings)
        if with_memory:
            bindings.extend(self.assistant.memory_bindings())
        return normalize_bindings(bindings=bindings)

    def validate(self, *, with_memory: bool = True) -> ValidationReport:
        """Static contract check for this chat (no run, no LLM).

        Seeds/terminals come from the pipeline definition; `resource_types=`
        adds typed resources, and `with_memory=True` includes the Chat-owned
        memory bindings that run in the runtime. Pass `False` for the
        pipeline/user wiring only.
        """
        from .validate import validate_contracts

        return validate_contracts(
            bindings=self.effective_bindings(with_memory=with_memory),
            seeds=[*self.pipeline.seed_types, *self.resource_types],
            terminal=list(self.pipeline.terminal_types),
            budget=self.assistant.budget,
            allow_cycles=self.pipeline.allow_cycles,
        )

    def describe(self, *, with_memory: bool = True) -> ContractReport:
        """The static contract plus seed/answer JSON Schemas.

        `with_memory=True` describes the effective chat contract, including the
        Chat-owned memory bindings; `False` describes the pipeline/user wiring.
        """
        from .contracts.report import ContractReport, describe_contracts

        base = describe_contracts(
            self.effective_bindings(with_memory=with_memory),
            branches=self.pipeline.branches if self.pipeline is not None else (),
        )
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
            seed_schema=(
                self.seed_type.model_json_schema()
                if self.seed_type is not None
                else None
            ),
            answer_schema=(
                self.answer_type.model_json_schema()
                if self.answer_type is not None
                else None
            ),
        )

    def router(self, **kwargs: Any) -> Any:
        """A FastAPI `APIRouter` for this chat (SSE, history, delete, health).

        Equivalent to `create_chat_router(chat, **kwargs)`; FastAPI is imported
        lazily, so the core package does not depend on it. Use `routes=` to
        expose `/chat`, `/chat/stream`, `/chat/history`, `/chat/clear`.
        """
        from .web import create_chat_router

        return create_chat_router(self, **kwargs)

    def http(self, **kwargs: Any) -> Any:
        """A ready FastAPI app for this chat (sessions, history, traces)."""
        from .web import create_chat_app

        return create_chat_app(self, **kwargs)

    def test_client(self, *, traces: bool = True) -> Any:
        """A copy with an isolated in-memory session store and traces."""
        from .testing.client import TestChat

        return TestChat(self, traces=traces)

    @property
    def store(self) -> SessionStore:
        """The underlying session store (used by `create_chat_router`)."""
        return self.assistant.store

    def reply_fallback(self) -> dict[str, Any]:
        return self.assistant.reply_fallback()


def _as_store(store: SessionStore | str | Path | None) -> SessionStore:
    from .checkpoints import FileKVBackend, InMemoryKVBackend

    if store is None:
        return SessionStore(InMemoryKVBackend())
    if isinstance(store, SessionStore):
        return store
    return SessionStore(FileKVBackend(str(store)))


__all__ = [
    "Chat",
    "ChatAssistant",
    "ChatConfigError",
    "ChatReply",
    "ChatEvent",
    "ChatEventKind",
    "ChatMemory",
    "default_session_state",
    "run_message",
]
