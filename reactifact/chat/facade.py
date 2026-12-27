"""The public `Chat` facade."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel

from ..artifacts import Artifact
from ..budget import Budget
from ..config import RunConfig
from ..context import Context
from ..invocation import Invocation
from ..resources import RuntimeResources
from ..runtime import Dispatcher, DispatchErrorHandler
from ..runtime.unit import normalize_groups
from ..session import SessionStore, SessionView
from ..streaming import ProgressEvent, ProgressKind
from .engine import _ChatEngine
from .events import ChatEvent
from .memory import ChatMemory
from .reply import ChatReply

if TYPE_CHECKING:
    from ..application import Application
    from ..contracts.report import ContractReport
    from ..flow import Flow
    from ..flow.compiled import CompiledFlow
    from ..validate import ValidationReport


async def _await_tracer_flush(tracer: Any) -> None:
    """Best-effort flush for tracers whose `flush` is async (or sync)."""
    flush = getattr(tracer, "flush", None)
    if not callable(flush):
        return
    with suppress(Exception):
        result = cast("Callable[[], Any]", flush)()
        if inspect.isawaitable(result):
            await result


class Chat:
    """The public, typed chat facade (the engine is internal).

    Open it as `app.chat(...)` from an `Application`
    (`app = Application(pipeline)`); `Chat(pipeline=...)` is the explicit form
    and accepts a `Pipeline` or `Application`. The pipeline supplies the
    user-message/answer types; `seed_factory`/`per_turn` cover app-specific
    hooks (a category, a vault). `config=RunConfig(...)` supplies the same run
    settings as `Application` (resources, tracing, budget, concurrency,
    lifespan); an app also contributes its validation and (unless `config=`
    overrides it) its tracer and trace store. `trace_store=` borrows an
    existing store (for example the app's) and never closes it. A raw
    `Pipeline` validates by default;
    `resource_types=` covers typed resources from a `RunConfig.resources`
    factory. `answer()` returns the typed `answer_type` instead of the
    transport payload.
    """

    def __init__(
        self,
        pipeline: Flow | CompiledFlow | Application | Any,
        *,
        config: RunConfig | None = None,
        validate: bool = True,
        resource_types: Sequence[type] = (),
        store: SessionStore | str | Path | None = None,
        trace_store: Any | None = None,
        seed_factory: Callable[[str, str, Mapping[str, Any]], BaseModel] | None = None,
        reply: Callable[[Context, str], dict[str, Any]] | ChatReply | None = None,
        session_state: Callable[[Context], dict[str, Any]] | None = None,
        memory: ChatMemory | None = None,
        session_save_policy: Literal["per_commit", "per_turn"] = "per_commit",
        status_kinds: Sequence[str] = (ProgressKind.STATUS, ProgressKind.TOOL),
        status_filter: Callable[[ProgressEvent], bool] | None = None,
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
        app_resources: RuntimeResources | None = None
        inherited_app_config = False
        app_overrides: Mapping[type[Any], Any] = {}
        parent_app: Any | None = None
        from ..application import Application
        from ..flow import Flow

        if isinstance(pipeline, Application):
            app = pipeline
            if config is None:
                parent_app = app
            app_overrides = app.overrides
            if config is None:
                config = app.config
                base = config or RunConfig()
                inherited_app_config = True
                app_trace_store = app.trace_store
                app_tracer = app.tracer
            validation = app.validation
            if app._resources_factory is None:
                app_resources = app.resources
            compiled = app.pipeline
        elif isinstance(pipeline, Flow):
            pipeline._require_endpoints()
            compiled = pipeline.pipeline
        else:
            compiled = cast("CompiledFlow", pipeline)
        agents = compiled.groups
        seed_type = compiled.seed_type
        seed_field = compiled.seed_field
        answer_type = compiled.answer_type
        # A pipeline contributes structure and seed/answer models; its
        # runtime settings live in Application/RunConfig.
        if validation is None and validate:
            validation_seeds: list[type | str] = [*resource_types]
            candidate = base.resources
            if isinstance(candidate, RuntimeResources):
                if app_overrides:
                    candidate = candidate.with_overrides(app_overrides)
                validation_seeds.extend(candidate.registered_types)
            if seed_type is not None:
                validation_seeds.append(seed_type)
            report = compiled.validate(
                extra_seed_types=validation_seeds,
                budget=base.budget,
            )
            report.raise_for_errors()
            validation = report
        pipeline_schedule = compiled.turn_schedule
        # Runtime settings come from RunConfig; resources are either the
        # app-wide instance or the per-turn factory on that config.
        resources = base.resources
        if resources is None:
            resources = app_resources
        budget = base.budget
        max_concurrency = base.max_concurrency
        tracer = base.tracer
        trace_sample = base.trace_sample
        lifespan = base.lifespan
        if parent_app is not None:
            lifespan = None
        on_agent_error = base.on_agent_error
        selected_traces = base.traces
        isolate_errors = base.isolate_errors or False
        if seed_type is None:
            raise TypeError("Chat requires a pipeline with seed_type=...")
        owns_resources = resources is None
        if resources is None:
            resources = RuntimeResources()
        if app_overrides:
            if callable(resources):
                factory = cast("Callable[..., RuntimeResources]", resources)

                @wraps(factory)
                def _wrapped_resources(*args: Any, **kwargs: Any) -> RuntimeResources:
                    return factory(*args, **kwargs).with_overrides(app_overrides)

                resources = _wrapped_resources

            else:
                resources = (resources or RuntimeResources()).with_overrides(
                    app_overrides
                )
        self.steps = compiled.steps
        self.agents = list(agents)
        self.pipeline: CompiledFlow = compiled
        self.config = config
        self.validation = validation
        self.seed_type = seed_type
        self.seed_field = seed_field
        self.answer_type = answer_type
        self.resource_types = tuple(resource_types)
        self.per_turn = per_turn
        self._seed_factory = seed_factory
        self.resources = resources
        self._owns_resources = owns_resources
        self._parent_app = parent_app
        self._entered_parent = False
        self.workspace_id = base.workspace_id
        self.trace_sample = trace_sample
        self.trace_store: Any = None
        self._owns_trace_store = True
        if trace_store is not None:
            # A caller-supplied store is borrowed: `close()` leaves it open.
            self.trace_store = trace_store
            self._owns_trace_store = False
            if tracer is None and selected_traces:
                from ..tracing import Tracer

                tracer = Tracer(
                    store=trace_store,
                    sample=trace_sample,
                    background=base.trace_background,
                )
        elif inherited_app_config and app_trace_store is not None:
            self.trace_store = app_trace_store
            self._owns_trace_store = False
        elif selected_traces:
            from ..tracing import TraceStore

            self.trace_store = (
                TraceStore(str(selected_traces))
                if isinstance(selected_traces, (str, Path))
                else selected_traces
                if not isinstance(selected_traces, bool)
                else TraceStore(":memory:")
            )
            if tracer is None:
                from ..tracing import Tracer

                tracer = Tracer(
                    store=self.trace_store,
                    sample=trace_sample,
                    background=base.trace_background,
                )
        if inherited_app_config and tracer is None and app_tracer is not None:
            tracer = app_tracer
        self.tracer = tracer
        self.lifespan = lifespan
        self.drain_unmatched_events = base.drain_unmatched_events
        self.post_turn = base.post_turn
        self._lifespan_cm: AbstractAsyncContextManager[RuntimeResources] | None = None
        self.resume_pending = resume_pending
        create = create_message or (
            self._resume_or_create if resume_pending else self._create_message
        )
        self._engine = _ChatEngine(
            agents=self.agents,
            store=_as_store(store),
            user_message=seed_type,
            reply=reply or self._default_reply,
            session_state=session_state,
            resources=resources,
            budget=budget,
            max_concurrency=max_concurrency,
            tracer=tracer,
            isolate_errors=isolate_errors,
            on_agent_error=on_agent_error,
            turn_schedule=pipeline_schedule,
            create_message=create,
            status_kinds=status_kinds,
            status_filter=status_filter,
            fallback_reply=fallback_reply,
            session_save_policy=session_save_policy,
            memory=memory,
            dispatcher=dispatcher,
            on_dispatch_error=on_dispatch_error,
            drain_unmatched_events=base.drain_unmatched_events,
            post_turn=base.post_turn,
            workspace_id=self.workspace_id,
            expectation_manifest=compiled.expectation_manifest,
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
        return cast(BaseModel, self.seed_type(**kwargs))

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
        artifact: Artifact[Any] | None = None
        if self.answer_type is not None:
            artifact = context.latest(self.answer_type)
        if artifact is None:
            for candidate in reversed(context.list_artifacts()):
                if not isinstance(candidate.data, self.seed_type):
                    artifact = candidate
                    break
        if artifact is None:
            return {"reply": self._engine._fallback_reply, "waiting": False}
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
        if self._parent_app is not None:
            app = self._parent_app
            if app.lifespan is not None and app._lifespan_cm is None:
                await app.__aenter__()
                self._entered_parent = True
            self._sync_parent_resources()
            return self
        if self.lifespan is not None:
            self._lifespan_cm = self.lifespan()
            self.resources = await self._lifespan_cm.__aenter__()
            self._owns_resources = False
            self._engine._resources = self.resources
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._parent_app is not None:
            if self._entered_parent:
                await self._parent_app.__aexit__(exc_type, exc, tb)
                self._entered_parent = False
            return
        if self._lifespan_cm is not None:
            await self._lifespan_cm.__aexit__(exc_type, exc, tb)
            self._lifespan_cm = None
            await _await_tracer_flush(self.tracer)
            self.close()
            return
        await self.aclose()

    async def aclose(self) -> None:
        """Close this Chat's trace store and any resources it created itself."""
        await _await_tracer_flush(self.tracer)
        self.close()
        if self._owns_resources and isinstance(self.resources, RuntimeResources):
            resources, self._owns_resources = self.resources, False
            await resources.aclose()

    def _sync_parent_resources(self) -> None:
        if self._parent_app is None:
            return
        if self._parent_app._resources_factory is None:
            resources = self._parent_app.resources
            if self._parent_app.overrides:
                resources = resources.with_overrides(self._parent_app.overrides)
            self.resources = resources
            self._engine._resources = resources

    def _check_lifespan(self) -> None:
        self._sync_parent_resources()
        if self._parent_app is not None:
            if (
                self._parent_app.lifespan is not None
                and self._parent_app._lifespan_cm is None
            ):
                raise RuntimeError(
                    "this Chat belongs to an Application with a lifespan; "
                    "enter `async with app:` (or its FastAPI lifespan) "
                    "before invoking it"
                )
            return
        if self.lifespan is not None and self._lifespan_cm is None:
            raise RuntimeError(
                "this Chat has a lifespan; use `async with chat:` and "
                "`await chat.invoke(...)`"
            )

    def close(self) -> None:
        """Close the trace store this Chat opened (an app store is shared)."""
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
            async for event in self._engine.stream(
                text,
                session_id=session_id,
                request=request,
                invocation=invocation,
            ):
                yield event
            return
        async with self.per_turn(text, session_id, request or {}):
            async for event in self._engine.stream(
                text,
                session_id=session_id,
                request=request,
                invocation=invocation,
            ):
                yield event

    async def respond_stream(
        self,
        session_id: str,
        question_id: str,
        answer: Mapping[str, Any] | BaseModel | str,
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> AsyncIterator[ChatEvent]:
        """Resume a pending `PendingQuestion` with a validated answer.

        Unlike a new chat message, `answer` is checked against the question's
        `resolution_schema` (`validate_answer`) before `Context.resume`: an
        invalid answer raises `AnswerValidationError`, an unknown question
        raises `LookupError`, and an already answered one raises
        `ChatConfigError` — none of these mutate the session. A question
        without a schema accepts a free-text string; a `Human[T]` question
        expects an object (mapping or model). After a valid answer the turn
        streams like any other chat turn (statuses, bridge artifacts, terminal
        message).
        """
        self._check_lifespan()
        if self.per_turn is None:
            async for event in self._engine.stream(
                "",
                session_id=session_id,
                request=request,
                invocation=invocation,
                resume=(question_id, answer),
            ):
                yield event
            return
        async with self.per_turn("", session_id, request or {}):
            async for event in self._engine.stream(
                "",
                session_id=session_id,
                request=request,
                invocation=invocation,
                resume=(question_id, answer),
            ):
                yield event

    async def respond(
        self,
        session_id: str,
        question_id: str,
        answer: Mapping[str, Any] | BaseModel | str,
        *,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> dict[str, Any]:
        """Resume a pending `PendingQuestion` and return the next reply payload.

        The typed counterpart of `invoke`: validates `answer` against
        `PendingQuestion.resolution_schema`, resumes the question, runs the
        resulting turn, and returns its terminal message payload.
        """
        payload: dict[str, Any] = {}
        async for event in self.respond_stream(
            session_id,
            question_id,
            answer,
            request=request,
            invocation=invocation,
        ):
            if event.kind == "message":
                payload = dict(event.payload)
        return payload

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
            return cast(BaseModel, self.answer_type.model_validate(raw))
        session = await self._engine._open(session_id)
        artifact = session.context.latest(self.answer_type)
        if artifact is None:
            raise LookupError(
                f"Chat.answer: no {self.answer_type.__name__} in session {session_id!r}"
            )
        return cast(BaseModel, artifact.data)

    async def session(self, session_id: str = "") -> SessionView:
        """Read-only access to a session for tests and diagnostics.

        Loads the session without invoking a per-turn resource factory; the
        returned view exposes `context` and `checkpoints`, not `save`/`delete`.
        """
        self._check_lifespan()
        session = await self._engine._open(session_id, build_resources=False)
        return SessionView(session)

    async def history(self, session_id: str = "") -> dict[str, Any]:
        self._check_lifespan()
        return await self._engine.history(session_id=session_id)

    @property
    def memory_agents(self) -> list[Any]:
        """The Chat-owned memory agents (empty when `memory=` is unset)."""
        return self._engine.memory_agents()

    def effective_agents(self, *, with_memory: bool = True) -> list[Any]:
        """The agents that actually run, optionally including Chat memory."""
        agents = list(self.agents)
        if with_memory:
            agents.extend(self._engine.memory_agents())
        return normalize_groups(groups=agents)

    def validate(self, *, with_memory: bool = True) -> ValidationReport:
        """Static contract check for this chat (no run, no LLM).

        Seeds/terminals come from the pipeline definition; `resource_types=`
        adds typed resources, and `with_memory=True` includes the Chat-owned
        memory agents that run in the runtime. Pass `False` for the
        pipeline/user wiring only.
        """
        from ..validate import validate_contracts

        return validate_contracts(
            groups=self.effective_agents(with_memory=with_memory),
            seeds=[*self.pipeline.seed_types, *self.resource_types],
            terminal=list(self.pipeline.terminal_types),
            budget=self._engine.budget,
            allow_cycles=self.pipeline.allow_cycles,
        )

    def describe(self, *, with_memory: bool = True) -> ContractReport:
        """The static contract plus seed/answer JSON Schemas.

        `with_memory=True` describes the effective chat contract, including the
        Chat-owned memory agents; `False` describes the pipeline/user wiring.
        """
        from ..contracts.report import ContractReport, describe_contracts

        base = describe_contracts(
            self.effective_agents(with_memory=with_memory),
            branches=self.pipeline.branches if self.pipeline is not None else (),
            stages=getattr(self.pipeline, "stages", ())
            if self.pipeline is not None
            else (),
        )
        return ContractReport(
            agents=base.agents,
            branches=base.branches,
            wiring=base.wiring,
            stages=base.stages,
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
        from ..web import create_chat_router

        return create_chat_router(self, **kwargs)

    def http(self, **kwargs: Any) -> Any:
        """A ready FastAPI app for this chat (sessions, history, traces)."""
        from ..web import create_chat_app

        return create_chat_app(self, **kwargs)

    def test_client(self, *, traces: bool = True) -> Any:
        """A copy with an isolated in-memory session store and traces."""
        from ..testing.client import TestChat

        return TestChat(self, traces=traces)

    @property
    def budget(self) -> Budget | None:
        return self._engine.budget

    @property
    def turn_schedule(self) -> Any:
        return self._engine.turn_schedule

    @property
    def memory(self) -> ChatMemory | None:
        return self._engine.memory

    @property
    def store(self) -> SessionStore:
        """The underlying session store (used by `create_chat_router`)."""
        return self._engine.store

    def reply_fallback(self) -> dict[str, Any]:
        return self._engine.reply_fallback()


def _as_store(store: SessionStore | str | Path | None) -> SessionStore:
    from ..checkpoints import FileKVBackend, InMemoryKVBackend

    if store is None:
        return SessionStore(InMemoryKVBackend())
    if isinstance(store, SessionStore):
        return store
    return SessionStore(FileKVBackend(str(store)))


__all__ = ["Chat"]
