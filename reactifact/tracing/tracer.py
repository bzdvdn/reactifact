"""Trace delivery: `Tracer` (observer) and `CompositeTracer` (fan-out).

`Tracer` is what the Runtime sees as the source of run events. It is configured
with one or more sinks (`TraceStore`, later Langfuse/Postgres) and on
`on_turn_end` pushes the collected `RunTrace` to each sink:

    Runtime(ctx, agents, tracer=Tracer(store=TraceStore("traces.db")))

`RecordingLLM` is a wrapper over the LLM provider: while tracing is enabled, it intercepts
`complete()` and writes `LLMCall` (tokens from `usage`, attribution to the agent via
a ContextVar inherited by child tasks). Producers know nothing about it — they simply
call `context.resources.llm` as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar, Token
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..consume import CorrelatedConsume
from ..decisions import Decision
from ..invocation import Invocation
from ..logging import get_logger
from ..observe import OperationKind, reset_active_trace, set_active_trace
from ..patches import Create, Link, Unlink, Update
from ..providers import LLMProvider, LLMRequest, LLMResponse, LLMResponseChunk
from ..tools import ToolRun, current_produce_name
from ..tools.native import ToolCallAccumulator, looks_like_tool_markup
from .models import (
    AgentContract,
    AgentSpan,
    ArtifactRef,
    LLMCall,
    OperationRun,
    RelationRef,
    RunTrace,
    StepRun,
    TraceLimits,
)
from .sampling import Sample, keep_trace
from .store import TraceSink, TraceStore

if TYPE_CHECKING:
    from ..commit import Commit, CommitRead, Write
    from ..context import Context
    from ..events import Event
    from ..patches import Patch
    from ..redaction import Redactor

logger = get_logger(__name__)

#: Up to what size to truncate artifact/response data in a trace.
TRACE_TRUNCATE = 1500

#: Agent currently executing in this asyncio context. Child tasks created
#: inside `agent.run()` (gather/create_task/TaskGroup, `asyncio.to_thread`)
#: inherit it, so `RecordingLLM` can attribute calls without per-task
#: registration.
_CURRENT_AGENT: ContextVar[str] = ContextVar("reactifact_current_agent", default="")


def set_current_agent(name: str) -> Token[str]:
    """Marks `name` as the current agent for this asyncio context."""
    return _CURRENT_AGENT.set(name)


def reset_current_agent(token: Token[str]) -> None:
    _CURRENT_AGENT.reset(token)


def current_agent_name() -> str:
    return _CURRENT_AGENT.get()


def _swallow_tracing_error(where: str, exc: BaseException) -> None:
    """Reports a tracing failure and lets the run continue (§54).

    Observability is best-effort by contract: a sink that is unreachable
    (Langfuse down, Postgres refusing connections), a custom `Tracer`
    callback that raises, or a malformed payload must never abort the
    business run it was only supposed to observe. Every tracer call site
    funnels its exceptions here and carries on; the trace for that step is
    simply dropped. `exc_info` keeps the failure debuggable in logs.
    """
    logger.warning(
        "tracing step %r failed; run continues without it: %s", where, exc, exc_info=exc
    )


def _redact(value: str, redactor: Redactor | None) -> str:
    """Applies `redactor` to trace text, best-effort.

    Same contract as sinks: a redactor that raises must not abort the run it
    was only supposed to sanitize — the original text is kept instead.
    """
    if redactor is None or not value:
        return value
    try:
        return redactor.redact(value)
    except Exception as exc:  # noqa: BLE001 — best-effort observability
        _swallow_tracing_error("redactor.redact", exc)
        return value


def _clip(value: str, limit: int | None = TRACE_TRUNCATE) -> str:
    if limit is None or len(value) <= limit:
        return value
    return value[:limit] + "…"


def _available_tool_names(request: LLMRequest) -> list[str]:
    """Names in `LLMRequest.extra["tools"]` (the OpenAI tool payload)."""
    raw = request.extra.get("tools") if request.extra else None
    if not isinstance(raw, (list, tuple)):
        return []
    names: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        name = function.get("name") if isinstance(function, dict) else item.get("name")
        if isinstance(name, str) and name:
            names.append(name)
    return names


def _raw_tool_calls(response: LLMResponse | None) -> list[dict[str, Any]]:
    """The native `message.tool_calls` entries, unchanged."""
    if response is None or not isinstance(response.raw, dict):
        return []
    choices = response.raw.get("choices")
    if not isinstance(choices, list) or not choices:
        return []
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    if not isinstance(calls, list):
        return []
    return [dict(item) for item in calls if isinstance(item, dict)]


def _parse_mode(response: LLMResponse | None, calls: list[dict[str, Any]]) -> str:
    if calls:
        return "native"
    if response is not None and looks_like_tool_markup(response.text):
        return "textual"
    return ""


def _message_fields(message: Any) -> tuple[str, Any]:
    """Reads role/content off a `Message` dataclass, dict, or pydantic-like object.

    `LLMRequest.messages` is typed `list[Message]` (a plain dataclass without
    `model_dump`), but providers/hand-rolled callers can also hand over dicts or
    pydantic models — only these two fields are ever traced, so attribute access
    covers all of them without assuming a serialization method.
    """
    if isinstance(message, dict):
        return str(message.get("role", "")), message.get("content")
    return str(getattr(message, "role", "")), getattr(message, "content", None)


def _clip_messages(
    messages: Iterable[Any], redactor: Redactor | None = None
) -> list[dict[str, Any]]:
    clipped: list[dict[str, Any]] = []
    for message in messages:
        role, content = _message_fields(message)
        text = _clip(str(content or ""))
        clipped.append({"role": role, "content": _redact(text, redactor)})
    return clipped


_WIRE_ID_KEYS = frozenset({"role", "type", "id", "tool_call_id", "name"})


def _clip_wire_value(
    value: Any,
    redactor: Redactor | None,
    limit: int | None,
    *,
    key: str = "",
) -> Any:
    if isinstance(value, str):
        if key in _WIRE_ID_KEYS:
            return _redact(value, redactor)
        return _redact(_clip(value, limit), redactor)
    if isinstance(value, Mapping):
        return {
            str(item_key): _clip_wire_value(item, redactor, limit, key=str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_clip_wire_value(item, redactor, limit) for item in value]
    return value


def _clip_wire_messages(
    messages: Sequence[Any],
    redactor: Redactor | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    """Clips/redacts full OpenAI-format messages while keeping tool fields."""
    clipped: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, Mapping):
            cleaned = _clip_wire_value(message, redactor, limit)
            if isinstance(cleaned, dict):
                clipped.append(cleaned)
        else:
            role, content = _message_fields(message)
            clipped.append(
                {
                    "role": role,
                    "content": _redact(_clip(str(content or ""), limit), redactor),
                }
            )
    return clipped


class Tracer:
    """Observer of runs for the Runtime (§54).

    Runtime invokes `on_turn_begin` / `on_agent_start` / `on_tool_start` /
    `on_tool_end` / `on_span` / `on_commit` (sync, no I/O) and `on_turn_end`
    (async — the sinks write to SQLite/Postgres/Langfuse). `on_turn_end`
    awaits each sink's `export`, so sinks are async stores.

    The lifecycle hooks are intentionally best-effort and non-blocking: a
    live UI (a Studio event log) can consume them, but must enqueue rather
    than do I/O in the callback. The finished `RunTrace` remains the source
    of truth; these hooks only make its construction observable.
    """

    def __init__(
        self,
        sink: TraceSink | None = None,
        *,
        store: TraceStore | None = None,
        sinks: Iterable[TraceSink] | None = None,
        limits: TraceLimits | None = None,
        sample: Sample = None,
        background: bool = False,
        background_queue_size: int = 1024,
        background_workers: int = 1,
        background_batch_size: int = 32,
    ):
        self.limits = limits or TraceLimits()
        #: Tail sampling: applied in `on_turn_end` before any sink sees the run.
        self.sample = sample
        self.sinks: list[TraceSink] = []
        if sink is not None:
            self.sinks.append(sink)
        if store is not None:
            self.sinks.append(store)
        if sinks is not None:
            self.sinks.extend(sinks)
        #: When true, `on_turn_end` only enqueues the finished trace and a
        #: background task exports it to the sinks, keeping the runtime's turn
        #: latency free of SQLite/Postgres/HTTP sink writes. Call `await
        #: tracer.flush()` (or `await tracer.aclose()`) before shutdown. A full
        #: queue drops the incoming trace with a warning (best-effort
        #: observability); use `False` (default) for durable synchronous export.
        self.background = background
        self.background_queue_size = max(1, int(background_queue_size))
        self.background_workers = max(1, int(background_workers))
        self.background_batch_size = max(1, int(background_batch_size))
        self._background_queue: asyncio.Queue[RunTrace] | None = None
        self._background_tasks: list[asyncio.Task[None]] = []
        self._background_loop: asyncio.AbstractEventLoop | None = None
        self._background_enqueued = 0
        self._background_exported = 0
        self._background_failed = 0
        self._background_dropped = 0

    def on_turn_begin(
        self, run_id: str, *, session_id: str, started_at: datetime
    ) -> None:
        pass

    def on_generation_start(self, run_id: str, generation: int) -> None:
        """Called when a new generation starts inside the current turn."""
        pass

    def on_llm_delta(
        self,
        agent: str,
        step: str,
        delta: str,
        provider: str,
        model: str,
        streamed: bool,
    ) -> None:
        """Called for streamed (or one-shot completed) LLM text.

        Only tracers that opt in via `wants_llm_deltas` receive it, so a normal
        `TraceStore`/metrics setup pays nothing per token.
        """
        pass

    @property
    def wants_llm_deltas(self) -> bool:
        """Whether this tracer needs `on_llm_delta` (opt-in; default `False`)."""
        return False

    def on_agent_start(self, agent: Any, event: Event, reads: list[CommitRead]) -> None:
        """Called before an agent's `run()` (after authorization)."""
        pass

    def on_agent_retry(self, agent: Any, attempt: int, error: BaseException) -> None:
        """Called after a failed attempt when the agent will be retried."""
        pass

    def on_tool_start(self, tool: str, args: dict[str, Any] | None) -> None:
        """Called before a tool executes; `args` is redacted or `None`."""
        pass

    def on_tool_end(self, run: ToolRun) -> None:
        """Called after a tool finishes (success or error)."""
        pass

    def on_commit(self, commit: Commit) -> None:
        """Called after a generation's patch is committed."""
        pass

    def on_span(self, span: AgentSpan) -> None:
        pass

    async def _export_trace(self, trace: RunTrace) -> None:
        for sink in self.sinks:
            try:
                await sink.export(trace)
            except Exception as exc:  # noqa: BLE001 — one bad sink must not fail the run
                _swallow_tracing_error(f"{type(sink).__name__}.export", exc)

    def _ensure_background_worker(self) -> asyncio.Queue[RunTrace]:
        loop = asyncio.get_running_loop()
        if (
            self._background_queue is None
            or self._background_loop is not loop
            or not self._background_tasks
            or any(task.done() for task in self._background_tasks)
        ):
            self._background_loop = loop
            self._background_queue = asyncio.Queue(maxsize=self.background_queue_size)
            self._background_tasks = [
                loop.create_task(self._background_worker(self._background_queue))
                for _ in range(self.background_workers)
            ]
        return self._background_queue

    async def _export_batch(self, batch: list[RunTrace]) -> None:
        if not batch:
            return
        for sink in self.sinks:
            name = type(sink).__name__
            export_many = getattr(sink, "export_many", None)
            if callable(export_many):
                try:
                    await export_many(batch)
                except Exception as exc:  # noqa: BLE001 — best-effort sink
                    if len(batch) > 1:
                        # One bad trace must not drop the whole batch.
                        for trace in batch:
                            try:
                                await sink.export(trace)
                                self._background_exported += 1
                            except Exception as inner:  # noqa: BLE001
                                self._background_failed += 1
                                _swallow_tracing_error(f"{name}.export", inner)
                    else:
                        self._background_failed += 1
                        _swallow_tracing_error(f"{name}.export_many", exc)
                    continue
                self._background_exported += len(batch)
                continue
            for trace in batch:
                try:
                    await sink.export(trace)
                    self._background_exported += 1
                except Exception as exc:  # noqa: BLE001 — one bad sink
                    self._background_failed += 1
                    _swallow_tracing_error(f"{name}.export", exc)

    async def _background_worker(self, queue: asyncio.Queue[RunTrace]) -> None:
        while True:
            first = await queue.get()
            batch = [first]
            while len(batch) < self.background_batch_size:
                try:
                    batch.append(queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                await self._export_batch(batch)
            finally:
                for _ in batch:
                    queue.task_done()

    def _enqueue_background(self, trace: RunTrace) -> None:
        queue = self._ensure_background_worker()
        try:
            queue.put_nowait(trace)
            self._background_enqueued += 1
        except asyncio.QueueFull:
            self._background_dropped += 1
            logger.warning(
                "tracing background queue is full (%d); dropping trace %s",
                queue.maxsize,
                trace.id,
            )

    @property
    def background_stats(self) -> dict[str, int]:
        """Snapshot of background queue/delivery counters (best-effort)."""
        queue = self._background_queue
        return {
            "queued": queue.qsize() if queue is not None else 0,
            "workers": len(self._background_tasks),
            "enqueued": self._background_enqueued,
            "exported": self._background_exported,
            "failed": self._background_failed,
            "dropped": self._background_dropped,
        }

    async def on_turn_end(self, trace: RunTrace) -> None:
        if not keep_trace(trace, self.sample):
            return
        if self.background:
            self._enqueue_background(trace)
            return
        await self._export_trace(trace)

    async def flush(self) -> None:
        """Waits for background-exported traces to reach every sink."""
        queue = self._background_queue
        tasks = self._background_tasks
        if queue is None or not tasks:
            return
        if self._background_loop is not asyncio.get_running_loop():
            raise RuntimeError(
                "Tracer.flush() must run on the same event loop as the exports"
            )
        await queue.join()

    async def aclose(self) -> None:
        """Flushes queued traces, then stops the background workers."""
        loop = self._background_loop
        if loop is None:
            return
        tasks = self._background_tasks
        queue = self._background_queue
        same_loop = loop is asyncio.get_running_loop()
        if same_loop and queue is not None:
            await queue.join()
        self._background_tasks = []
        self._background_queue = None
        self._background_loop = None
        for task in tasks:
            if not task.done():
                task.cancel()
        if same_loop:
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task


class RecordingLLM(LLMProvider):
    """LLM wrapper: records calls (prompt/response/tokens) into `on_call`.

    With `on_delta`, streamed chunks are also forwarded as they arrive (and a
    non-streamed `complete()` emits one final delta). The callback is opt-in
    (`Tracer.wants_llm_deltas`), sync, and best-effort: it must not block.
    """

    def __init__(
        self,
        inner: LLMProvider,
        on_call: Callable[[LLMCall], None],
        agent_of: Callable[[], str],
        provider: str = "",
        redactor: Redactor | None = None,
        truncate: int | None = TRACE_TRUNCATE,
        on_delta: Callable[[str, str, str, bool], None] | None = None,
    ):
        self._inner = inner
        self._on_call = on_call
        self._agent_of = agent_of
        self._provider = provider or type(inner).__name__
        self._model = str(getattr(inner, "model", "") or "")
        self._redactor = redactor
        self._truncate = truncate
        self._on_delta = on_delta

    async def complete(self, request: LLMRequest) -> LLMResponse:
        started_at = datetime.now(UTC)
        started = time.monotonic()
        try:
            response = await self._inner.complete(request)
        except Exception as exc:  # noqa: BLE001 — record and re-raise
            self._safe_record(
                request,
                None,
                (time.monotonic() - started) * 1000,
                str(exc),
                started_at,
            )
            raise
        self._safe_delta(response.text, streamed=False)
        self._safe_record(
            request,
            response,
            (time.monotonic() - started) * 1000,
            None,
            started_at,
        )
        return response

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMResponseChunk]:
        """Yields the provider's chunks and records one `LLMCall` at the end.

        The extra layer is deliberately cheap: chunks are appended to a list
        (never `text +=`), the buffer is capped at `truncate`, and `_record`
        runs once — in `finally` — not per chunk. When `on_delta` is set, each
        chunk is forwarded (sync, best-effort) for a live UI.
        """
        started_at = datetime.now(UTC)
        started = time.monotonic()
        parts: list[str] = []
        reasoning_parts: list[str] = []
        reason_size = 0
        size = 0
        limit = self._truncate
        text_truncated = False
        reasoning_truncated = False
        usage: dict[str, Any] = {}
        finish_reason: str | None = None
        tool_calls = ToolCallAccumulator()
        error: str | None = None
        try:
            async for chunk in self._inner.stream(request):
                if chunk.usage:
                    usage.update(chunk.usage)
                if chunk.finish_reason is not None:
                    finish_reason = chunk.finish_reason
                if chunk.tool_calls:
                    tool_calls.feed(chunk.tool_calls)
                if chunk.reasoning:
                    if limit is None:
                        reasoning_parts.append(chunk.reasoning)
                    elif reason_size < limit:
                        take = chunk.reasoning[: limit - reason_size]
                        reasoning_parts.append(take)
                        reason_size += len(take)
                        if len(take) < len(chunk.reasoning):
                            reasoning_truncated = True
                    else:
                        reasoning_truncated = True
                if chunk.text:
                    if limit is None:
                        parts.append(chunk.text)
                    elif size < limit:
                        take = chunk.text[: limit - size]
                        parts.append(take)
                        size += len(take)
                        if len(take) < len(chunk.text):
                            text_truncated = True
                    else:
                        text_truncated = True
                if chunk.text:
                    self._safe_delta(chunk.text, streamed=True)
                yield chunk
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 — record and re-raise
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            text = "".join(parts)
            reasoning = "".join(reasoning_parts)
            if text_truncated and limit is not None:
                # `_record` clips to `limit` and adds the ellipsis itself;
                # passing the marker through keeps that single clip honest.
                text += "…"
            if reasoning_truncated and limit is not None:
                reasoning += "…"
            raw_calls = tool_calls.raw_tool_calls()
            raw: dict[str, Any] | None = None
            if raw_calls:
                raw = {
                    "choices": [
                        {
                            "message": {
                                "content": text,
                                "tool_calls": raw_calls,
                            },
                            "finish_reason": finish_reason,
                        }
                    ]
                }
            self._safe_record(
                request,
                LLMResponse(
                    text=text,
                    raw=raw,
                    finish_reason=finish_reason,
                    usage=usage,
                    reasoning=reasoning,
                ),
                (time.monotonic() - started) * 1000,
                error,
                started_at,
            )

    def _safe_record(
        self,
        request: LLMRequest,
        response: LLMResponse | None,
        latency_ms: float,
        error: str | None,
        started_at: datetime,
    ) -> None:
        """`_record`, isolated: losing one LLMCall must not fail the LLM call.

        The error path matters most: if recording raised while handling the
        provider's own exception, it would mask that original error.
        """
        try:
            self._record(request, response, latency_ms, error, started_at)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("RecordingLLM._record", exc)

    def _safe_delta(self, text: str, *, streamed: bool) -> None:
        """Forwards one LLM text chunk, isolated from the provider call."""
        if self._on_delta is None or not text:
            return
        try:
            self._on_delta(text, self._provider, self._model, streamed)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("RecordingLLM._delta", exc)

    def _record(
        self,
        request: LLMRequest,
        response: LLMResponse | None,
        latency_ms: float,
        error: str | None,
        started_at: datetime,
    ) -> None:
        usage = dict(response.usage if response is not None else {})
        raw_calls = _raw_tool_calls(response)
        wire_messages = (
            request.extra.get("messages")
            if isinstance(request.extra, Mapping)
            else None
        )
        if isinstance(wire_messages, list) and wire_messages:
            recorded_messages = _clip_wire_messages(
                wire_messages, self._redactor, self._truncate
            )
        else:
            recorded_messages = _clip_messages(request.messages, self._redactor)
        call = LLMCall(
            agent=self._agent_of(),
            step=current_produce_name(),
            provider=self._provider,
            model=self._model,
            messages=recorded_messages,
            response=(
                _redact(_clip(response.text, self._truncate), self._redactor)
                if response is not None
                else ""
            ),
            reasoning=(
                _redact(_clip(response.reasoning, self._truncate), self._redactor)
                if response is not None and response.reasoning
                else ""
            ),
            available_tools=_available_tool_names(request),
            tool_calls=raw_calls,
            parse_mode=_parse_mode(response, raw_calls),
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            response_format=request.response_format,
            prompt_hash=request.prompt_hash,
            prompt_tokens=int(usage.get("prompt_tokens") or usage.get("prompt") or 0),
            completion_tokens=int(
                usage.get("completion_tokens") or usage.get("completion") or 0
            ),
            latency_ms=round(latency_ms, 1),
            started_at=started_at,
            error=_redact(error, self._redactor) if error else error,
        )
        self._on_call(call)


class CompositeTracer(Tracer):
    """Distributes events to all passed observers (local + Langfuse)."""

    def __init__(
        self,
        tracers: Iterable[Tracer],
        *,
        limits: TraceLimits | None = None,
    ):
        self.tracers = list(tracers)
        self.limits = limits or TraceLimits()

    def on_turn_begin(
        self, run_id: str, *, session_id: str, started_at: datetime
    ) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_turn_begin(
                    run_id, session_id=session_id, started_at=started_at
                )
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_turn_begin", exc)

    def on_generation_start(self, run_id: str, generation: int) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_generation_start(run_id, generation)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(
                    f"{type(tracer).__name__}.on_generation_start", exc
                )

    def on_llm_delta(
        self,
        agent: str,
        step: str,
        delta: str,
        provider: str,
        model: str,
        streamed: bool,
    ) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_llm_delta(agent, step, delta, provider, model, streamed)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_llm_delta", exc)

    @property
    def wants_llm_deltas(self) -> bool:
        return any(
            getattr(tracer, "wants_llm_deltas", False) for tracer in self.tracers
        )

    def on_agent_start(self, agent: Any, event: Event, reads: list[CommitRead]) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_agent_start(agent, event, reads)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_agent_start", exc)

    def on_agent_retry(self, agent: Any, attempt: int, error: BaseException) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_agent_retry(agent, attempt, error)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_agent_retry", exc)

    def on_tool_start(self, tool: str, args: dict[str, Any] | None) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_tool_start(tool, args)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_tool_start", exc)

    def on_tool_end(self, run: ToolRun) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_tool_end(run)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_tool_end", exc)

    def on_commit(self, commit: Commit) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_commit(commit)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_commit", exc)

    def on_span(self, span: AgentSpan) -> None:
        for tracer in self.tracers:
            try:
                tracer.on_span(span)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_span", exc)

    async def on_turn_end(self, trace: RunTrace) -> None:
        for tracer in self.tracers:
            try:
                await tracer.on_turn_end(trace)
            except Exception as exc:  # noqa: BLE001 — isolate one bad tracer
                _swallow_tracing_error(f"{type(tracer).__name__}.on_turn_end", exc)

    async def flush(self) -> None:
        for tracer in self.tracers:
            flush = getattr(tracer, "flush", None)
            if callable(flush):
                try:
                    await flush()
                except Exception as exc:  # noqa: BLE001
                    _swallow_tracing_error(f"{type(tracer).__name__}.flush", exc)

    async def aclose(self) -> None:
        for tracer in self.tracers:
            close = getattr(tracer, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception as exc:  # noqa: BLE001
                    _swallow_tracing_error(f"{type(tracer).__name__}.aclose", exc)


class OperationScope:
    """An in-progress non-LLM operation, used to nest embedding/index calls.

    Created by `RunTracer.start_operation`; `finish` records the operation and
    resets the active parent, so a later call records at the previous level.
    """

    def __init__(
        self,
        owner: RunTracer,
        operation: OperationRun,
        token: Token[OperationRun | None],
    ) -> None:
        self._owner = owner
        self.operation = operation
        self._token = token
        self._started = time.monotonic()
        self._finished = False

    @property
    def id(self) -> str:
        return self.operation.id

    @property
    def depth(self) -> int:
        return self.operation.depth

    @property
    def attributes(self) -> dict[str, Any]:
        return self.operation.attributes

    def finish(
        self,
        *,
        ok: bool = True,
        error: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        """Record the operation once and pop it from the active stack."""
        if self._finished:
            return
        self._finished = True
        try:
            self.operation.latency_ms = round(
                (time.monotonic() - self._started) * 1000.0, 1
            )
            self.operation.ok = ok
            if error:
                self.operation.error = _redact(
                    _clip(error, self._owner._truncate),
                    self._owner._redactor,
                )
            if attributes:
                self.operation.attributes.update(
                    self._owner._clean_attributes(attributes)
                )
            self._owner._append_operation(self.operation)
        except Exception as exc:  # noqa: BLE001 — observability is best-effort
            _swallow_tracing_error("record_operation", exc)
        finally:
            self._owner._active_operation.reset(self._token)


class RunTracer:
    """Runtime's tracing collaborator (§54).

    Builds `ArtifactRef`/`RelationRef`/`AgentSpan`/`RunTrace` and delivers
    them to the configured `Tracer`, so `Runtime` only calls into this at a
    few well-defined points instead of interleaving span-building with the
    dispatch loop. Owns: wrapping `resources.llm` in `RecordingLLM` at turn
    start (on the runtime's per-turn resources copy), the task→agent
    attribution that wrapper needs to attribute an LLM call to the agent that
    made it, the per-turn span buffer, and the
    artifact-data truncation cache (`ArtifactRef.data` is memoized per
    `(artifact_id, version)` for one turn, since the same artifact is often
    referenced — as a read — by several spans in a generation).

    A no-op when `tracer` is None (the common case, no tracing configured):
    every method still works, `record_span` just returns `None` and nothing
    is buffered or sent anywhere.
    """

    def __init__(self, context: Context, tracer: Tracer | CompositeTracer | None):
        self._context = context
        self.tracer = tracer
        self._agent_by_task: dict[asyncio.Task[Any], str] = {}
        self._pending_llm: dict[str, list[LLMCall]] = {}
        self._pending_ops: dict[str, list[OperationRun]] = {}
        self._active_operation: ContextVar[OperationRun | None] = ContextVar(
            "reactifact_active_operation", default=None
        )
        self._operation_seq = 0
        self._active_token: Token[Any | None] | None = None
        self._trace_data_cache: dict[tuple[str, int], str] = {}
        self._redactor = getattr(context.resources, "redactor", None)
        self._truncate: int | None = TRACE_TRUNCATE
        self.run_id = ""
        self.spans: list[AgentSpan] = []
        self.decisions: list[Decision] = []
        #: The invocation of the current run (set by `Runtime.arun`).
        self.invocation: Invocation | None = None
        #: Workspace/scope of this run (copied onto `RunTrace.scope`), so a
        #: self-hosted dashboard can filter traces per workspace.
        self.scope = ""
        #: Parent run (subflow/branch) and branch label, copied onto `RunTrace`.
        self.parent_run_id = ""
        self.branch = ""
        #: PendingQuestions resumed by this turn (copied onto `RunTrace`).
        self.resumed_question_ids: list[str] = []
        #: Compatibility scalar: first resumed question this turn.
        self.resumed_question_id = ""
        #: PendingQuestions created by this turn's committed patches.
        self.asked_question_ids: list[str] = []
        #: App-provided run metadata (copied onto `RunTrace.metadata`).
        self.metadata: dict[str, str] = {}
        #: Wall-clock start of the current turn, used as the trace's `started_at`
        #: (and the origin for the dashboard's timeline).
        self.started_at: datetime | None = None
        #: Write-time trace caps (see `TraceLimits` on the tracer). When a
        #: cap is hit, the span/ref/call is dropped and the trace is marked
        #: truncated instead of letting a runaway run exhaust memory.
        limits = getattr(tracer, "limits", None) or TraceLimits()
        self._max_spans = limits.max_spans
        self._max_refs = limits.max_refs_per_span
        self._max_llm = limits.max_llm_calls_per_span
        self._max_ops = limits.max_operations_per_span
        self._max_decisions = limits.max_decisions
        self._truncate = limits.max_data_chars
        self.truncated = False

    @property
    def enabled(self) -> bool:
        return self.tracer is not None

    @property
    def data_char_limit(self) -> int | None:
        """The resolved per-text trace cap (`TraceLimits.max_data_chars`)."""
        return self._truncate

    # ---- task -> agent attribution, for RecordingLLM.agent_of ----

    def register_task(self, task: asyncio.Task[Any] | None, agent_name: str) -> None:
        if task is not None:
            self._agent_by_task[task] = agent_name

    def unregister_task(self, task: asyncio.Task[Any] | None) -> None:
        if task is not None:
            self._agent_by_task.pop(task, None)

    def _current_agent_name(self) -> str:
        agent = current_agent_name()
        if agent:
            return agent
        # Backward-compatible fallback for detached tasks explicitly
        # registered by a caller; child tasks of an agent inherit the
        # ContextVar instead.
        task = asyncio.current_task()
        if task is None:
            return ""
        return self._agent_by_task.get(task, "")

    def _record_llm(self, call: LLMCall) -> None:
        self._pending_llm.setdefault(call.agent, []).append(call)

    def _clean_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return _redact(_clip(value, self._truncate), self._redactor)
        if isinstance(value, Mapping):
            return {str(key): self._clean_value(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean_value(item) for item in value]
        return value

    def _clean_attributes(self, attributes: dict[str, Any]) -> dict[str, Any]:
        return {key: self._clean_value(value) for key, value in attributes.items()}

    def _next_operation_id(self) -> str:
        self._operation_seq += 1
        return f"op:{self._operation_seq}"

    def _append_operation(self, operation: OperationRun) -> None:
        if self.tracer is None or not operation.agent:
            return
        self._pending_ops.setdefault(operation.agent, []).append(operation)

    def start_operation(
        self,
        kind: OperationKind | str,
        name: str,
        *,
        attributes: dict[str, Any] | None = None,
    ) -> OperationScope:
        """Opens a parent operation so nested embed/index calls get a parent."""
        parent = self._active_operation.get()
        operation = OperationRun(
            agent=self._current_agent_name(),
            step=current_produce_name(),
            kind=kind,
            name=name,
            id=self._next_operation_id(),
            parent_id=parent.id if parent is not None else "",
            depth=parent.depth + 1 if parent is not None else 0,
            attributes=self._clean_attributes(attributes or {}),
            started_at=datetime.now(UTC),
        )
        token = self._active_operation.set(operation)
        return OperationScope(self, operation, token)

    def record_operation(
        self,
        *,
        kind: OperationKind | str,
        name: str,
        latency_ms: float,
        ok: bool = True,
        error: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        """Records one knowledge/embedding/index call for the current span."""
        if self.tracer is None:
            return
        try:
            agent = self._current_agent_name()
            if not agent:
                return
            parent = self._active_operation.get()
            operation = OperationRun(
                agent=agent,
                step=current_produce_name(),
                kind=kind,
                name=name,
                id=self._next_operation_id(),
                parent_id=parent.id if parent is not None else "",
                depth=parent.depth + 1 if parent is not None else 0,
                latency_ms=round(latency_ms, 1),
                ok=ok,
                error=(
                    _redact(_clip(error, self._truncate), self._redactor)
                    if error
                    else None
                ),
                attributes=self._clean_attributes(attributes or {}),
                started_at=datetime.now(UTC)
                - timedelta(milliseconds=max(0.0, latency_ms)),
            )
            self._append_operation(operation)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("record_operation", exc)

    def _record_llm_delta(
        self, delta: str, provider: str, model: str, streamed: bool
    ) -> None:
        """Forwards a live LLM chunk to tracers that opted into deltas."""
        if self.tracer is None:
            return
        try:
            self.tracer.on_llm_delta(
                self._current_agent_name(),
                current_produce_name(),
                delta,
                provider,
                model,
                streamed,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_llm_delta", exc)

    # ---- ArtifactRef / RelationRef builders ----

    def _artifact_data(self, artifact_id: str) -> Any | None:
        artifact = self._context.get(artifact_id)
        return artifact.data if artifact is not None else None

    def artifact_ref(
        self,
        artifact_id: str,
        version: int,
        op_type: str,
        model: Any | None,
        *,
        data_type: str = "",
    ) -> ArtifactRef:
        data: str | None = None
        if model is not None:
            key = (artifact_id, version)
            data = self._trace_data_cache.get(key)
            if data is None:
                data = _redact(
                    _clip(
                        json.dumps(model.model_dump(mode="json"), ensure_ascii=False),
                        self._truncate,
                    ),
                    self._redactor,
                )
                self._trace_data_cache[key] = data
        resolved_type = type(model).__name__ if model is not None else data_type
        return ArtifactRef(
            artifact_id=artifact_id,
            version=version,
            op_type=op_type,
            data_type=resolved_type,
            data=data,
        )

    @staticmethod
    def _type_name(artifact_id: str, context: Context | None) -> str:
        artifact = context.get(artifact_id) if context is not None else None
        data = artifact.data if artifact is not None else None
        return type(data).__name__ if data is not None else ""

    def record_patch_questions(self, patch: Any, commit: Any) -> None:
        """Collects PendingQuestions created by a committed patch for the run.

        Captured from the patch/commit, not from clipped `ArtifactRef.data`, so
        the ask-run link stays exact even when trace payloads are truncated.
        """
        if self.tracer is None:
            return
        try:
            from ..interrupt import PendingQuestion
            from ..patches import Create

            created = {
                write.artifact_id
                for write in getattr(commit, "writes", ())
                if getattr(write, "op_type", "") == "create"
            }
            for op in getattr(patch, "operations", ()):
                if not isinstance(op, Create) or not isinstance(
                    op.data, PendingQuestion
                ):
                    continue
                artifact_id = getattr(op, "artifact_id", "") or getattr(op, "id", "")
                if (
                    artifact_id
                    and artifact_id in created
                    and artifact_id not in self.asked_question_ids
                ):
                    self.asked_question_ids.append(artifact_id)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("record_patch_questions", exc)

    def read_refs(self, reads: list[CommitRead]) -> list[ArtifactRef]:
        return [
            self.artifact_ref(
                read.artifact_id,
                read.version,
                "read",
                self._artifact_data(read.artifact_id),
            )
            for read in reads
        ]

    def write_refs(
        self,
        patch: Patch,
        writes: list[Write],
        *,
        fallback_types: Mapping[str, str] | None = None,
    ) -> list[ArtifactRef]:
        try:
            if self._max_refs is not None and len(writes) > self._max_refs:
                self.truncated = True
                writes = writes[: self._max_refs]
            ops_by_id: dict[str, tuple[str, Any | None]] = {}
            for op in patch.operations:
                # Link/Unlink also carry `artifact_id` (the edge source); they
                # must not overwrite the Create/Update entry for that artifact.
                if isinstance(op, (Link, Unlink)):
                    continue
                artifact_id = getattr(op, "artifact_id", None)
                if artifact_id is None:
                    continue
                if isinstance(op, Create):
                    model: Any | None = op.data
                elif isinstance(op, Update):
                    model = op.new_data
                else:
                    model = None
                ops_by_id[artifact_id] = (op.to_dict().get("type", ""), model)
            refs: list[ArtifactRef] = []
            for w in writes:
                op_type, model = ops_by_id.get(w.artifact_id, ("", None))
                data_type = (fallback_types or {}).get(w.artifact_id, "")
                refs.append(
                    self.artifact_ref(
                        w.artifact_id,
                        w.version,
                        op_type,
                        model,
                        data_type=data_type,
                    )
                )
            return refs
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("write_refs", exc)
            return []

    def relation_refs(self, patch: Patch) -> list[RelationRef]:
        """Provenance edges (`patch.link`) recorded for the span (§34)."""
        try:
            refs: list[RelationRef] = []
            for op in patch.operations:
                if not isinstance(op, Link):
                    continue
                if self._max_refs is not None and len(refs) >= self._max_refs:
                    self.truncated = True
                    break
                refs.append(
                    RelationRef(
                        source_id=op.artifact_id,
                        relation=op.relation,
                        target_id=op.target_id,
                        source_type=self._type_name(op.artifact_id, self._context),
                        target_type=self._type_name(op.target_id, self._context),
                    )
                )
            return refs
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("relation_refs", exc)
            return []

    # ---- per-turn lifecycle ----

    def begin_turn(
        self,
        *,
        session_id: str,
        scope: str = "",
        metadata: dict[str, str] | None = None,
        parent_run_id: str = "",
        branch: str = "",
        resumed_question_id: str = "",
        resumed_question_ids: Sequence[str] | None = None,
    ) -> None:
        if self.tracer is None:
            return
        # Install the recording wrapper at turn start, not at Runtime
        # construction: the Runtime copies `resources` for the turn (see
        # `Runtime._begin_turn`), so wrapping the copy keeps a resources
        # instance shared across sessions/turns free of stacked wrappers.
        llm = self._context.resources.llm
        if llm is not None:
            wants_deltas = getattr(self.tracer, "wants_llm_deltas", False)
            self._context.resources.llm = RecordingLLM(
                llm,
                on_call=self._record_llm,
                agent_of=self._current_agent_name,
                redactor=self._redactor,
                truncate=self._truncate,
                on_delta=self._record_llm_delta if wants_deltas else None,
            )
        self.run_id = str(uuid.uuid4())
        self.spans = []
        self._pending_ops = {}
        self._operation_seq = 0
        self._active_operation.set(None)
        self.decisions = []
        self.truncated = False
        self.scope = scope
        self.parent_run_id = parent_run_id
        self.branch = branch
        resolved_resumed: list[str] = []
        for qid in (
            *(resumed_question_ids or ()),
            *([resumed_question_id] if resumed_question_id else ()),
        ):
            if qid and qid not in resolved_resumed:
                resolved_resumed.append(qid)
        self.resumed_question_ids = resolved_resumed
        self.resumed_question_id = resolved_resumed[0] if resolved_resumed else ""
        self.asked_question_ids = []
        self.metadata = dict(metadata or {})
        self._trace_data_cache = {}
        self.started_at = datetime.now(UTC)
        self._active_token = set_active_trace(self)
        try:
            self.tracer.on_turn_begin(
                self.run_id, session_id=session_id, started_at=datetime.now(UTC)
            )
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_turn_begin", exc)

    def decision(self, decision: Decision) -> None:
        """Buffer one explainability decision for this run."""
        if self.tracer is None:
            return
        if (
            self._max_decisions is not None
            and len(self.decisions) >= self._max_decisions
        ):
            self.truncated = True
            return
        if self._redactor is not None:
            decision = decision.model_copy(
                update={
                    "reason": _redact(decision.reason, self._redactor),
                    "detail": {
                        key: _redact(value, self._redactor)
                        for key, value in decision.detail.items()
                    },
                }
            )
        self.decisions.append(decision)

    def generation_started(self, generation: int) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_generation_start(self.run_id, generation)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_generation_start", exc)

    def agent_started(self, agent: Any, event: Event, reads: list[CommitRead]) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_agent_start(agent, event, reads)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_agent_start", exc)

    def agent_retried(self, agent: Any, attempt: int, error: BaseException) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_agent_retry(agent, attempt, error)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_agent_retry", exc)

    def tool_started(self, tool: str, args: dict[str, Any] | None) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_tool_start(tool, args)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_tool_start", exc)

    def tool_ended(self, run: ToolRun) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_tool_end(run)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_tool_end", exc)

    def committed(self, commit: Commit) -> None:
        if self.tracer is None:
            return
        try:
            self.tracer.on_commit(commit)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_commit", exc)

    def record_span(
        self,
        agent: Any,
        event: Event,
        reads: list[CommitRead],
        latency_ms: float,
        *,
        error: BaseException | None = None,
        produces: list[tuple[str, int, float, datetime]] | None = None,
        tools: list[ToolRun] | None = None,
    ) -> AgentSpan | None:
        """Builds, buffers and delivers one span — or a no-op if disabled.

        `error is not None` covers the isolated-error path; the success path
        (a span whose `writes`/`relations` are filled in once the patch is
        applied, see `Runtime._commit_patches_to_apply`) passes it as `None`.
        `produces` is the ``(name, operations, latency_ms, started_at)`` list the agent's
        `execute()` recorded for this event.
        """
        if self.tracer is None:
            return None
        if self._max_spans is not None and len(self.spans) >= self._max_spans:
            self.truncated = True
            return None
        try:
            if self._max_refs is not None and len(reads) > self._max_refs:
                self.truncated = True
                reads = reads[: self._max_refs]
            llm_calls = self._pending_llm.pop(agent.name, [])
            if self._max_llm is not None and len(llm_calls) > self._max_llm:
                self.truncated = True
                llm_calls = llm_calls[: self._max_llm]
            operations = self._pending_ops.pop(agent.name, [])
            if self._max_ops is not None and len(operations) > self._max_ops:
                self.truncated = True
                operations = operations[: self._max_ops]
            if self._max_refs is not None and tools is not None:
                tools = tools[: self._max_refs]
            declared_consumes = getattr(agent, "consumes", None) or []
            consumes = [
                part.__name__
                for c in declared_consumes
                if isinstance(c, CorrelatedConsume)
                for part in c.require
            ]
            consumes.extend(
                getattr(c.artifact_type, "__name__", str(c.artifact_type))
                for c in declared_consumes
                if not isinstance(c, CorrelatedConsume) and c.artifact_type is not None
            )
            produces_declared = [
                getattr(p, "name", type(p).__name__) for p in (agent.steps or [])
            ]
            declared_tools = getattr(agent, "tools", ()) or ()
            if isinstance(declared_tools, dict):
                declared_tools = declared_tools.values()
            tools_declared = [
                getattr(t, "name", type(t).__name__) for t in declared_tools
            ]
            span = AgentSpan(
                agent=agent.name,
                stage=str(getattr(agent, "stage", "") or ""),
                event_type=event.type.value,
                event_artifact_type=(
                    event.artifact_type.__name__
                    if isinstance(event.artifact_type, type)
                    else str(event.artifact_type)
                ),
                event_artifact_id=event.artifact_id,
                contract=AgentContract(
                    consumes=consumes,
                    produces=produces_declared,
                    tools=tools_declared,
                    priority=agent.priority,
                ),
                produces=[
                    StepRun(
                        name=name,
                        operations=operations,
                        latency_ms=latency,
                        started_at=started_at,
                    )
                    for name, operations, latency, started_at in (produces or [])
                ],
                tools=tools or [],
                operations=operations,
                reads=self.read_refs(reads),
                latency_ms=latency_ms,
                llm_calls=llm_calls,
                error=(
                    _redact(f"{type(error).__name__}: {error}", self._redactor)
                    if error is not None
                    else None
                ),
                # The span is recorded after its agent finished (delivery is
                # once per generation), so the true start is the record time
                # minus the measured latency — this keeps parallel agents'
                # bars side by side on the dashboard timeline.
                started_at=datetime.now(UTC) - timedelta(milliseconds=latency_ms),
            )
            self.spans.append(span)
            self.tracer.on_span(span)
            return span
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_span", exc)
            return None

    async def end_turn(
        self, *, session_id: str, duration_ms: float, outcome: str
    ) -> None:
        if self._active_token is not None:
            from contextlib import suppress

            with suppress(ValueError):
                reset_active_trace(self._active_token)
            self._active_token = None
        if self.tracer is None:
            return
        trace = RunTrace(
            id=self.run_id,
            session_id=session_id,
            started_at=self.started_at or datetime.now(UTC),
            duration_ms=duration_ms,
            outcome=outcome,
            scope=self.scope,
            parent_run_id=self.parent_run_id,
            branch=self.branch,
            resumed_question_id=self.resumed_question_id,
            resumed_question_ids=list(self.resumed_question_ids),
            asked_question_ids=list(self.asked_question_ids),
            metadata=self.metadata,
            spans=self.spans,
            decisions=self.decisions,
            invocation_id=self.invocation.id if self.invocation is not None else "",
            invocation_scope=(
                self.invocation.scope if self.invocation is not None else ""
            ),
            idempotency_key=(
                self.invocation.idempotency_key
                if self.invocation is not None
                and self.invocation.idempotency_key is not None
                else ""
            ),
            trace_truncated=self.truncated,
        )
        try:
            await self.tracer.on_turn_end(trace)
        except Exception as exc:  # noqa: BLE001 — best-effort observability
            _swallow_tracing_error("on_turn_end", exc)
