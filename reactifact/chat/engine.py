"""The internal session/turn engine behind `Chat`."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal

from pydantic import BaseModel

from ..budget import Budget
from ..context import Context
from ..events import Event
from ..invocation import Invocation
from ..resources import RuntimeResources
from ..runtime import Dispatcher, DispatchErrorHandler, Runtime
from ..session import Session, SessionStore
from ..streaming import ProgressEvent, ProgressKind
from ._log import logger
from .errors import ChatConfigError
from .events import ChatEvent, ChatEventKind, _fallback_payload
from .hooks import _invocation_storage_key, _resolve, _resolve_with_session
from .memory import ChatMemory, _digest_build
from .reply import ChatReply, default_session_state
from .turn import run_message


class _ChatEngine:
    """Internal session/turn engine used by `Chat`.

    `Chat` resolves the pipeline, `RunConfig` and resources once and passes the
    concrete values here. The engine owns sessions, per-session locks, the turn
    loop, invocation claim/replay, memory agents and history.
    `resources=` accepts a value or a callable (resolved per request, so a
    fresh `RuntimeResources` can replace providers).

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
    `Runtime`: give an agent that uses `Act(...)` a way to actually send
    its outbound side effects from a chat turn, with the same once-per-stable-id
    delivery `Runtime(dispatcher=...)` provides. Without it, a chat turn that
    records a `PendingAction` leaves it `pending` (the runtime warns) for someone
    to drain later.

    `resources=`/`create_message=` may optionally take the current turn's
    `ResourceContext` — `resources=lambda ctx: build_resources(ctx.session_id)`
    (e.g. to attach an authenticated user looked up from the session) and
    `create_message=lambda ctx, text, session_id: ...` — detected from each
    callable's own arity, so the pre-existing zero/two-arg shapes keep
    working unchanged. Without this, per-request data (who's asking, not
    just what they asked) has no way into a turn short of a contextvar/
    side-channel set by the caller before `stream()`/`invoke()` — `resources=`
    and `create_message=` were otherwise the only two hooks in this class
    that never saw it.

    Runtime settings (`budget`, `max_concurrency`, `tracer`,
    `isolate_errors`, `on_agent_error`) are already resolved by `Chat`; this
    class does not read `RunConfig` or pipeline metadata.
    """

    def __init__(
        self,
        *,
        store: SessionStore,
        agents: Sequence[Any],
        user_message: type[BaseModel],
        reply: Callable[[Context, str], dict[str, Any]] | ChatReply,
        session_state: Callable[[Context], dict[str, Any]] | None = None,
        resources: RuntimeResources | Callable[..., RuntimeResources] | None = None,
        budget: Budget | None = None,
        max_concurrency: int | None = None,
        tracer: Any = None,
        create_message: Callable[..., str] | None = None,
        status_kinds: Sequence[str] = (ProgressKind.STATUS, ProgressKind.TOOL),
        status_filter: Callable[[ProgressEvent], bool] | None = None,
        fallback_reply: str = "No reply assembled.",
        isolate_errors: bool = False,
        on_agent_error: Callable[[Any, Event, BaseException], None] | None = None,
        session_save_policy: Literal["per_commit", "per_turn"] = "per_commit",
        memory: ChatMemory | None = None,
        dispatcher: Dispatcher | None = None,
        on_dispatch_error: DispatchErrorHandler | None = None,
        turn_schedule: Any = None,
        drain_unmatched_events: bool = True,
        post_turn: Callable[[Context], Any] | None = None,
        workspace_id: str = "",
        expectation_manifest: Any | None = None,
    ):
        if agents is None:
            raise TypeError("_ChatEngine requires agents=")
        self.store = store
        self._agents = list(agents)
        self._user_message = user_message
        self._reply = reply
        self._session_state = session_state
        self._resources = resources
        self._budget = budget
        self._max_concurrency = max_concurrency
        self._tracer = tracer
        self._create_message = create_message
        self._status_kinds = tuple(status_kinds)
        self._status_filter = status_filter
        self._fallback_reply = fallback_reply
        self._isolate_errors = bool(isolate_errors)
        self._on_agent_error = on_agent_error
        self._session_save_policy: Literal["per_commit", "per_turn"] = (
            session_save_policy
        )
        self._memory = memory
        self._turn_schedule = turn_schedule
        self._dispatcher = dispatcher
        self._on_dispatch_error = on_dispatch_error
        self._drain_unmatched_events = drain_unmatched_events
        self._post_turn = post_turn
        self.workspace_id = workspace_id
        self._expectation_manifest = expectation_manifest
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
            session = await self.store.open(session_id, resources=resources)
            if build_resources:
                manifest = self._expectation_manifest
                expectations = getattr(manifest, "expectations", None)
                if manifest is not None and expectations:
                    manifest_id = f"expectation-manifest:{manifest.manifest_sha256}"
                    if session.context.get(manifest_id) is None:
                        session.context.create(manifest, id=manifest_id)
            return session
        except Exception:
            # A callable `resources=` built a fresh per-turn instance; if the
            # store fails to open the session nothing else will close it.
            if build_resources and callable(self._resources) and resources is not None:
                with suppress(Exception):
                    await resources.aclose()
            raise

    def memory_agents(self) -> list[Any]:
        """The bounded-memory agent implied by `memory=`, or none."""
        memory = self._memory
        if memory is None:
            return []
        from ..flow import Flow
        from ..recipes.context_budget import add_token_budget_compactor
        from ..recipes.memory import (
            add_rolling_digest_summarizer,
            add_window_pruner,
        )

        message_types = memory.resolved_message_types()
        if memory.summarize is not None:
            if memory.summary_type is None:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            if not message_types:
                raise ValueError(
                    "ChatMemory.summarize needs message_type and summary_type"
                )
            flow = Flow("memory")
            ports = [flow.input(t).subclasses() for t in message_types]
            if memory.max_tokens is not None:
                add_token_budget_compactor(
                    flow,
                    source=ports,
                    artifact_type=memory.summary_type,
                    max_tokens=memory.max_tokens,
                    keep_recent=memory.keep if memory.keep is not None else 1,
                    token_counter=memory.token_counter,
                    summarize=memory.summarize,
                    build=_digest_build(memory.summary_type, memory.build_summary),
                    digest_id=memory.digest_id,
                    name="memory",
                )
                return flow.groups
            # `keep` is the raw window the caller wants; the summarizer's
            # default trigger (12) must not undercut a larger window or it
            # rejects the configuration with "trigger must be >= window".
            window = memory.keep if memory.keep is not None else 8
            add_rolling_digest_summarizer(
                flow,
                source=ports,
                artifact_type=memory.summary_type,
                summarize=memory.summarize,
                build=_digest_build(memory.summary_type, memory.build_summary),
                window=window,
                trigger=max(12, window),
                digest_id=memory.digest_id,
                name="memory",
            )
            return flow.groups
        if memory.keep is not None:
            if not message_types:
                raise ValueError("ChatMemory.keep needs message_type")
            flow = Flow("memory")
            ports = [flow.input(t).subclasses() for t in message_types]
            add_window_pruner(
                flow,
                source=ports,
                keep=memory.keep,
                name="memory",
            )
            return flow.groups
        return []  # compaction-only: no message-level memory agent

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
            groups=[*self._agents, *self.memory_agents()],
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
            drain_unmatched_events=self._drain_unmatched_events,
            post_turn=self._post_turn,
            trace_scope=self.workspace_id,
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
                "chat._ChatEngine: invocation replay failed for %r", session_id
            )
            return _fallback_payload(self._fallback_reply)

    async def stream(
        self,
        text: str,
        session_id: str = "",
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
        resume: tuple[str, Any] | None = None,
    ) -> AsyncIterator[ChatEvent]:
        """Stream one turn: ``session`` → ``status``/``tool``… → ``message``.

        With ``resume=(question_id, answer)`` the turn enters by answering a
        pending question (typed or free-text) instead of creating a user
        message; entry validation errors propagate so adapters can report them.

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
        covers calls made through this `_ChatEngine` instance — the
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
                            yield ChatEvent(
                                kind=ChatEventKind.SESSION, session_id=session_id
                            )
                            yield ChatEvent(
                                kind=ChatEventKind.MESSAGE,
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
                            yield ChatEvent(
                                kind=ChatEventKind.SESSION, session_id=session_id
                            )
                            yield ChatEvent(
                                kind=ChatEventKind.MESSAGE,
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
                    "chat._ChatEngine: configuration error for session %r",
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
                    "chat._ChatEngine: failed to open session %r", session_id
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
                    kind=ChatEventKind.MESSAGE,
                    session_id=session_id,
                    payload=_fallback_payload(self._fallback_reply),
                )
                return
            yield ChatEvent(kind=ChatEventKind.SESSION, session_id=session_id)
            message_ids: list[str] = []
            saved_before = session.context._persisted_saves
            turn_completed = False
            try:
                async for event in run_message(
                    runtime,
                    text,
                    user_message=self._user_message,
                    reply=self._reply,
                    create_message=self._create_message,
                    status_kinds=self._status_kinds,
                    status_filter=self._status_filter,
                    fallback_reply=self._fallback_reply,
                    session_id=session_id,
                    request=request,
                    invocation=inv,
                    on_message=message_ids.append,
                    resume=resume,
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
                turn_completed = True
            finally:
                try:
                    memory = self._memory
                    compact_before = session.context.compacted_at
                    if memory is not None and memory.compact_commits is not None:
                        session.context.compact(keep_commits=memory.compact_commits)
                    persisted_version, persisted_compacted = (
                        session.context.persisted_state(session.session_id)
                    )
                    # Runtime already saves during the turn (per_commit saves at
                    # each generation boundary; per_turn saves once before
                    # returning). Skip the duplicate final write only when that
                    # completed normally and nothing changed since (e.g. no
                    # memory compaction). Crashes/partial turns always save.
                    already_saved = (
                        turn_completed
                        and session.context._persisted_saves > saved_before
                        and persisted_version == session.context.version
                        and persisted_compacted == session.context.compacted_at
                        and session.context.compacted_at == compact_before
                    )
                    if not already_saved:
                        await session.save()  # persist the conversation after turn
                except Exception:
                    logger.exception(
                        "chat._ChatEngine: failed to save session %r", session_id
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
                            "chat._ChatEngine: failed to close per-turn resources %r",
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
            logger.exception("chat._ChatEngine: history open failed %r", session_id)
            return {"messages": []}
        if not session.loaded:
            return {"messages": []}
        if self._session_state is not None:
            return self._session_state(session.context)
        return default_session_state(session.context, user_message=self._user_message)

    def reply_fallback(self) -> dict[str, Any]:
        """The honest terminal payload when nothing was assembled (§59)."""
        return {"reply": self._fallback_reply, "waiting": False}


__all__ = ["_ChatEngine"]
