"""`Application`: the runnable app around a `Pipeline` definition."""

from __future__ import annotations

import asyncio
import atexit
import copy
import threading
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar, cast

from pydantic import BaseModel

from .artifacts import Artifact
from .budget import Budget
from .config import RunConfig
from .context import Context
from .invocation import Invocation
from .policy import RetryPolicy
from .request import CurrentRequest
from .resources import (
    ResourceContext,
    ResourcesFactory,
    RuntimeResources,
    call_resources_factory,
)
from .runtime import RunResult, Runtime
from .tools import Tool, ToolError, ToolOutput

if TYPE_CHECKING:
    from .chat import Chat
    from .contracts.report import ContractReport
    from .daemon import Daemon, SeedSource
    from .validate import ValidationReport

_T = TypeVar("_T")
_DEFERRED_RUNNERS: list[asyncio.Runner] = []


def _close_runner_quietly(runner: asyncio.Runner) -> None:
    try:
        loop = runner.get_loop()
    except RuntimeError:
        return
    if loop.is_closed():
        return
    with suppress(Exception):
        runner.close()


def _close_deferred_runners() -> None:
    while _DEFERRED_RUNNERS:
        runner = _DEFERRED_RUNNERS.pop()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            _close_runner_quietly(runner)
            continue
        thread = threading.Thread(
            target=_close_runner_quietly,
            args=(runner,),
            name="reactifact-app-finalize",
            daemon=True,
        )
        thread.start()
        thread.join()


atexit.register(_close_deferred_runners)


def _close_runner_best_effort(runner: asyncio.Runner) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _close_runner_quietly(runner)
        return
    # `Runner.close()` drives its loop with `run_until_complete`, which cannot
    # run while another event loop is active on this thread. Defer cleanup so
    # GC during an unrelated `asyncio.run(...)` cannot emit pending-coroutine
    # warnings or touch the running loop.
    _DEFERRED_RUNNERS.append(runner)


async def _flush_tracer(tracer: Any) -> None:
    """Best-effort flush of a tracer's optional async `flush()` method."""
    flush = getattr(tracer, "flush", None)
    if callable(flush):
        with suppress(Exception):
            await cast(Callable[[], Awaitable[None]], flush)()


class Application:
    """A runnable app built from a `Pipeline` definition.

    Constructing an application validates the static contract by default and
    freezes the definition, so a built app cannot drift from its wiring:

    ```python
    app = Application(pipeline, config=RunConfig(traces=True))
    result = app.run(seed)
    ```

    It owns resources, budget, tracing, concurrency and overrides; the
    definition stays available as ``app.pipeline``. Use `run()`/`arun()` for
    one-shot execution, `chat()` for multi-turn sessions, and `http()`/
    `router()`/`as_tool()`/`test_client()` for transport adapters.

    ``validation`` is the `ValidationReport` produced during construction, or
    ``None`` when ``validate=False`` skipped the check. ``strict=True`` turns
    validation warnings into errors.
    """

    def __init__(
        self,
        pipeline: Any,
        config: RunConfig | None = None,
        *,
        validate: bool = True,
        strict: bool = False,
        resource_types: Sequence[type] = (),
    ) -> None:
        base = config or RunConfig()
        spec = base.resources
        auto_resources = (
            spec.registered_types if isinstance(spec, RuntimeResources) else ()
        )
        resolved_resource_types = tuple(
            dict.fromkeys([*resource_types, *auto_resources])
        )
        report = pipeline._finalize(
            budget=base.budget,
            validate=validate,
            strict=strict,
            resource_types=resolved_resource_types,
        )
        self._resources_factory: ResourcesFactory | None = (
            spec if callable(spec) else None
        )
        self.resources = (
            spec if isinstance(spec, RuntimeResources) else RuntimeResources()
        )
        self._owns_resources = spec is None
        self.pipeline = pipeline
        self.config = config
        self.resource_types = resolved_resource_types
        self.validation = report
        self.turn_schedule = pipeline.turn_schedule
        self.workspace_id = base.workspace_id
        self.budget = base.budget
        self.max_concurrency = base.max_concurrency
        self.isolate_errors = base.isolate_errors or False
        self.on_agent_error = base.on_agent_error
        self.drain_unmatched_events = base.drain_unmatched_events
        self.post_turn = base.post_turn
        self.lifespan = base.lifespan
        self.trace_sample = base.trace_sample
        self.trace_store: Any = None
        # A store created from `traces=True` or a path belongs to this app. An
        # instance is borrowed: the caller (or the composition root) owns it.
        self._owns_trace_store = isinstance(base.traces, (str, Path, bool))
        self.tracer = base.tracer
        if base.traces:
            from .tracing import TraceStore

            self.trace_store = (
                TraceStore(str(base.traces))
                if isinstance(base.traces, (str, Path))
                else (
                    base.traces
                    if not isinstance(base.traces, bool)
                    else TraceStore(":memory:")
                )
            )
            if self.tracer is None:
                from .tracing import Tracer

                self.tracer = Tracer(
                    store=self.trace_store,
                    sample=self.trace_sample,
                    background=base.trace_background,
                )
        self._overrides: dict[type[Any], Any] = {}
        self._lifespan_cm: AbstractAsyncContextManager[RuntimeResources] | None = None
        self.last_context: Context | None = None
        self.last_result: RunResult | None = None
        # Sync entry points (`run`/`run_context`) reuse one event loop instead
        # of calling `asyncio.run` per turn. That keeps loop-bound resources
        # (trace background workers, Postgres pools, async locks) alive across
        # turns; `close()`/`aclose()` flush and close it.
        self._runner: asyncio.Runner | None = None
        self._runner_thread: int | None = None

    @property
    def steps(self) -> Sequence[Any] | None:
        return cast(Sequence[Any] | None, self.pipeline.steps)

    @property
    def groups(self) -> list[Any]:
        """The wiring units (canonical name)."""
        return cast(list[Any], self.pipeline.groups)

    @property
    def branches(self) -> tuple[Any, ...]:
        return cast(tuple[Any, ...], self.pipeline.branches)

    @property
    def seed_types(self) -> tuple[type | str, ...]:
        return cast(tuple[type | str, ...], self.pipeline.seed_types)

    @property
    def terminal_types(self) -> tuple[type | str, ...]:
        return cast(tuple[type | str, ...], self.pipeline.terminal_types)

    @property
    def name(self) -> str:
        return cast(str, self.pipeline.name)

    @property
    def seed_type(self) -> type[BaseModel] | None:
        return cast(type[BaseModel] | None, self.pipeline.seed_type)

    @property
    def answer_type(self) -> type[BaseModel] | None:
        return cast(type[BaseModel] | None, self.pipeline.answer_type)

    async def __aenter__(self) -> Application:
        if self.lifespan is not None:
            self._lifespan_cm = self.lifespan()
            self.resources = await self._lifespan_cm.__aenter__()
            self._owns_resources = False
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._lifespan_cm is not None:
            await self._lifespan_cm.__aexit__(exc_type, exc, tb)
            self._lifespan_cm = None
            await _flush_tracer(self.tracer)
            self.close()
            return
        await self.aclose()

    async def aclose(self) -> None:
        """Close this app's trace store and the resources it owns.

        Resources passed in through `RunConfig.resources` are caller-owned and
        are left open; a lifespan owns its resources and is closed by
        `async with app:` instead. Use this at real shutdown when the app was
        not entered as a context manager. A background tracer is flushed first
        so queued traces reach the store before it closes.
        """
        if self._runner is not None:
            try:
                await asyncio.to_thread(
                    self._shutdown_runner_sync, close_resources=True
                )
            finally:
                self.close()
            return
        await _flush_tracer(self.tracer)
        self.close()
        if self._owns_resources and self.resources is not None:
            resources, self._owns_resources = self.resources, False
            await resources.aclose()

    def _ensure_runner(self) -> asyncio.Runner:
        current_thread = threading.get_ident()
        if self._runner is None:
            # `loop_factory` avoids installing the private loop as the
            # process/thread current event loop (asyncio.run does), so mixing
            # sync `run()` with external `asyncio.run`/`arun()` keeps working.
            self._runner = asyncio.Runner(loop_factory=asyncio.new_event_loop)
            self._runner_thread = current_thread
        elif self._runner_thread != current_thread:
            raise RuntimeError(
                "Application's sync runner is bound to another thread; "
                "use a separate Application per thread or close it there"
            )
        return self._runner

    @staticmethod
    def _ensure_not_in_running_loop() -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise RuntimeError(
            "Application sync run cannot be called from a running event loop; "
            "use `await app.arun(...)` instead"
        )

    def _run_sync(self, coro: Coroutine[Any, Any, _T]) -> _T:
        try:
            runner = self._ensure_runner()
            return runner.run(coro)
        except BaseException:
            coro.close()
            raise

    async def _flush_owned_resources(self, close_resources: bool) -> None:
        await _flush_tracer(self.tracer)
        if close_resources and self._owns_resources and self.resources is not None:
            resources, self._owns_resources = self.resources, False
            await resources.aclose()

    def _shutdown_runner_sync(self, *, close_resources: bool = False) -> None:
        runner = self._runner
        if runner is None:
            return
        self._runner = None
        self._runner_thread = None
        try:
            runner.run(self._flush_owned_resources(close_resources))
        finally:
            runner.close()

    def _shutdown_runner(self, *, close_resources: bool = False) -> None:
        if self._runner is None:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._shutdown_runner_sync(close_resources=close_resources)
            return
        errors: list[BaseException] = []

        def shutdown() -> None:
            try:
                self._shutdown_runner_sync(close_resources=close_resources)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(
            target=shutdown,
            name="reactifact-app-close",
            daemon=True,
        )
        thread.start()
        thread.join()
        if errors:
            raise errors[0]

    def override(self, kind: type[Any], instance: Any) -> Application:
        """Replace a typed resource for this application (tests, local fakes)."""
        self._overrides[kind] = instance
        return self

    def clear_overrides(self) -> Application:
        """Drop every `override` and fall back to the configured resources."""
        self._overrides.clear()
        return self

    @property
    def overrides(self) -> Mapping[type[Any], Any]:
        """Read-only view of the typed overrides set by `override()`."""
        return MappingProxyType(dict(self._overrides))

    def validate(
        self,
        *,
        budget: Budget | None = None,
        extra_seed_types: Sequence[type | str] = (),
        extra_terminal_types: Sequence[type | str] = (),
        resource_types: Sequence[type] = (),
    ) -> ValidationReport:
        resources = tuple(dict.fromkeys([*self.resource_types, *resource_types]))
        return cast(
            "ValidationReport",
            self.pipeline.validate(
                budget=budget or self.budget,
                extra_seed_types=extra_seed_types,
                extra_terminal_types=extra_terminal_types,
                resource_types=resources,
            ),
        )

    def describe(self) -> ContractReport:
        return cast("ContractReport", self.pipeline.describe())

    def mermaid(self, *, with_stages: bool = True) -> str:
        return cast(str, self.pipeline.mermaid(with_stages=with_stages))

    def router(self, **kwargs: Any) -> Any:
        """A FastAPI `APIRouter` with `/run`, `/stream` and `/health`."""
        from .web import create_pipeline_router

        return create_pipeline_router(self, **kwargs)

    def http(self, **kwargs: Any) -> Any:
        """A ready FastAPI app around this application's pipeline."""
        from .web import create_http_app

        return create_http_app(self, **kwargs)

    def test_client(self, *, traces: bool = True) -> Any:
        """An isolated copy of this app with an in-memory trace store."""
        from .testing.client import TestPipeline

        return TestPipeline(self, traces=traces)

    def chat(self, **kwargs: Any) -> Chat:
        """Open a `Chat` session over this app.

        Accepts every `Chat` argument except ``pipeline`` (the app supplies it);
        ``config=`` replaces the app run config as a whole (and opens its
        own trace store).
        """
        from .chat import Chat

        if kwargs.get("pipeline") is not None:
            raise TypeError("Application.chat supplies its own pipeline")
        kwargs.pop("pipeline", None)
        config = kwargs.get("config")
        if (
            config is not None
            and self.workspace_id
            and not getattr(config, "workspace_id", "")
        ):
            kwargs["config"] = replace(config, workspace_id=self.workspace_id)
        return Chat(pipeline=self, **kwargs)

    def daemon(
        self,
        *,
        seed_source: SeedSource,
        interval: float = 60.0,
        run_once: bool = False,
        max_ticks: int | None = None,
        raise_on_error: bool = False,
        install_signal_handlers: bool = True,
        stop_event: asyncio.Event | None = None,
    ) -> Daemon:
        """Run this app on an interval with graceful shutdown.

        The app supplies resources, tracing and budget; `seed_source(tick)`
        returns the seed for each tick, or `None` to skip it.
        """
        from .daemon import Daemon

        return Daemon(
            self,
            seed_source=seed_source,
            interval=interval,
            run_once=run_once,
            max_ticks=max_ticks,
            raise_on_error=raise_on_error,
            install_signal_handlers=install_signal_handlers,
            stop_event=stop_event,
        )

    def as_tool(
        self,
        *,
        name: str | None = None,
        description: str | None = None,
        destructive: bool = False,
        retry: RetryPolicy | None = None,
        timeout: float | None = None,
    ) -> Tool:
        """Expose this application as a `Tool` (MCP, tool loops, agent-as-tool)."""
        if self.seed_type is None or self.answer_type is None:
            raise TypeError("Application.as_tool requires seed_type= and answer_type=")
        return _ApplicationTool(
            self,
            name=name,
            description=description,
            destructive=destructive,
            retry=retry,
            timeout=timeout,
        )

    def runtime(self, context: Context, **kwargs: Any) -> Runtime:
        """Bind this app's configuration to an existing `Context`.

        The context keeps its own sources and typed resources; the app fills a
        missing ``llm`` from ``config=``, applies `override()` fakes, and
        contributes the pipeline, budget, tracer, concurrency and error policy.
        Pass any `Runtime` keyword (`session=`, `dispatcher=`, `scheduler=`,
        `session_save_policy=`, …) to refine the turn; `pipeline=` is implied.
        The merged resources are bound to the context, so a later
        `clear_overrides()` does not undo them — use a fresh context.
        """
        self._require_lifespan()
        if kwargs.get("pipeline") is not None:
            raise TypeError("Application.runtime supplies its own pipeline")
        kwargs.pop("pipeline", None)
        merged = self._merged_resources(context.resources)
        if merged is not context.resources:
            context.resources = merged
        self._seed_expectation_manifest(context)
        self.last_context = context
        options: dict[str, Any] = {
            "budget": self.budget,
            "tracer": self.tracer,
            "trace_scope": self.workspace_id,
            "max_concurrency": self.max_concurrency,
            "isolate_errors": self.isolate_errors,
            "on_agent_error": self.on_agent_error,
            "drain_unmatched_events": self.drain_unmatched_events,
            "post_turn": self.post_turn,
        }
        options.update(kwargs)
        return Runtime(context, pipeline=self.pipeline, **options)

    def _seed_expectation_manifest(self, context: Context) -> None:
        """Pre-register this flow's expectations before the first turn."""
        manifest = getattr(self.pipeline, "expectation_manifest", None)
        if manifest is None or not getattr(manifest, "expectations", None):
            return
        manifest_id = f"expectation-manifest:{manifest.manifest_sha256}"
        if context.get(manifest_id) is None:
            context.create(manifest, id=manifest_id)

    def _require_lifespan(self) -> None:
        if self.lifespan is not None and self._lifespan_cm is None:
            raise RuntimeError(
                "this Application has a lifespan; use `async with app:` "
                "and `await app.arun(...)`"
            )

    def _merged_resources(
        self,
        base: RuntimeResources,
        *,
        override_llm: bool = False,
    ) -> RuntimeResources:
        """Apply the app's default llm/overrides to a context's resources.

        Context resources stay authoritative: ``llm`` is filled only when the
        context has none (unless ``override_llm`` is set for a fresh app
        context), and `override()` fakes always win.
        """
        resources = base
        app_llm = self.resources.llm if self.resources is not None else None
        if app_llm is not None and (override_llm or resources.llm is None):
            resources = copy.copy(resources)
            resources.llm = app_llm
        if self._overrides:
            resources = resources.with_overrides(self._overrides)
        return resources

    def _resource_context(
        self,
        request: Mapping[str, Any] | None = None,
        *,
        session_id: str = "",
        tick: int | None = None,
    ) -> ResourceContext:
        return ResourceContext(
            session_id=session_id,
            request=CurrentRequest(request or {}),
            tick=tick,
        )

    def _prepare(
        self,
        seed: Artifact[Any] | Any,
        request: Mapping[str, Any] | None = None,
        *,
        tick: int | None = None,
    ) -> tuple[Context, Runtime, RuntimeResources | None]:
        self._require_lifespan()
        expected = tuple(
            item for item in self.pipeline.seed_types if isinstance(item, type)
        )
        if expected:
            data = seed.data if isinstance(seed, Artifact) else seed
            if not isinstance(data, expected):
                names = " or ".join(item.__name__ for item in expected)
                raise TypeError(
                    f"Application {self.name!r} expects a {names} seed, "
                    f"got {type(data).__name__}"
                )
        owned: RuntimeResources | None = None
        if self._resources_factory is not None:
            owned = call_resources_factory(
                self._resources_factory, self._resource_context(request, tick=tick)
            )
            resources = owned
        else:
            resources = self.resources or RuntimeResources()
        context = Context(resources=resources)
        if isinstance(seed, Artifact):
            if context.get(seed.id) is None:
                context.create(seed.data, id=seed.id)
        else:
            context.create(seed)
        return context, self.runtime(context), owned

    async def _arun_prepared(
        self,
        context: Context,
        runtime: Runtime,
        owned: RuntimeResources | None,
        *,
        max_iterations: int,
        budget: Budget | None,
        request: Mapping[str, Any] | None,
        invocation: Invocation | None,
    ) -> RunResult:
        try:
            runs = await runtime.arun(
                max_iterations=max_iterations,
                budget=budget,
                request=request,
                invocation=invocation,
            )
            return self._finish(context, runtime, runs)
        finally:
            if owned is not None:
                await owned.aclose()

    def run(
        self,
        seed: Artifact[Any] | Any,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
        tick: int | None = None,
    ) -> RunResult:
        """Seed one artifact, run to completion, return a `RunResult`."""
        self._ensure_not_in_running_loop()
        self._ensure_runner()
        context, runtime, owned = self._prepare(seed, request, tick=tick)
        return self._run_sync(
            self._arun_prepared(
                context,
                runtime,
                owned,
                max_iterations=max_iterations,
                budget=budget or self.budget,
                request=request,
                invocation=invocation,
            )
        )

    def run_context(
        self,
        context: Context,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> RunResult:
        """Run over a prepared context instead of seeding a fresh one.

        Use it when the caller already owns the inputs (several seeded
        artifacts, stable ids for reproducibility, or a restored session).
        """
        self._ensure_not_in_running_loop()
        self._ensure_runner()
        runtime = self.runtime(context)
        return self._run_sync(
            self._arun_prepared(
                context,
                runtime,
                None,
                max_iterations=max_iterations,
                budget=budget or self.budget,
                request=request,
                invocation=invocation,
            )
        )

    async def arun_context(
        self,
        context: Context,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> RunResult:
        """Async form of `run_context()`."""
        runtime = self.runtime(context)
        runs = await runtime.arun(
            max_iterations=max_iterations,
            budget=budget or self.budget,
            request=request,
            invocation=invocation,
        )
        return self._finish(context, runtime, runs)

    async def arun(
        self,
        seed: Artifact[Any] | Any,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
        tick: int | None = None,
    ) -> RunResult:
        """Async form of `run()`."""
        context, runtime, owned = self._prepare(seed, request, tick=tick)
        return await self._arun_prepared(
            context,
            runtime,
            owned,
            max_iterations=max_iterations,
            budget=budget or self.budget,
            request=request,
            invocation=invocation,
        )

    def answer(
        self,
        seed: Artifact[Any] | Any,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> BaseModel:
        """Run once and return the typed `answer_type` artifact."""
        if self.answer_type is None:
            raise TypeError("Application.answer requires answer_type=...")
        result = self.run(
            seed,
            max_iterations=max_iterations,
            budget=budget,
            request=request,
            invocation=invocation,
        )
        artifact = result.context.latest(self.answer_type)
        if artifact is None:
            raise LookupError(
                f"Application.answer: no {self.answer_type.__name__} was produced"
            )
        return artifact.data

    async def aanswer(
        self,
        seed: Artifact[Any] | Any,
        *,
        max_iterations: int = 100,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> BaseModel:
        """Async form of `answer()`."""
        if self.answer_type is None:
            raise TypeError("Application.aanswer requires answer_type=...")
        result = await self.arun(
            seed,
            max_iterations=max_iterations,
            budget=budget,
            request=request,
            invocation=invocation,
        )
        artifact = result.context.latest(self.answer_type)
        if artifact is None:
            raise LookupError(
                f"Application.aanswer: no {self.answer_type.__name__} was produced"
            )
        return artifact.data

    async def astream(
        self,
        seed: Artifact[Any] | Any,
        *,
        max_iterations: int = 1000,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
        tick: int | None = None,
    ) -> AsyncIterator[Any]:
        """Yield progress events; `last_result` is filled at the end."""
        context, runtime, owned = self._prepare(seed, request, tick=tick)
        try:
            async for event in runtime.astream(
                budget=budget or self.budget,
                max_iterations=max_iterations,
                request=request,
                invocation=invocation,
            ):
                yield event
            runs = runtime.last_stats.runs if runtime.last_stats else 0
            self._finish(context, runtime, runs)
        finally:
            if owned is not None:
                await owned.aclose()

    async def astream_context(
        self,
        context: Context,
        *,
        max_iterations: int = 1000,
        budget: Budget | None = None,
        request: Mapping[str, Any] | None = None,
        invocation: Invocation | None = None,
    ) -> AsyncIterator[Any]:
        """Stream a prepared context; `last_result` is filled at the end."""
        runtime = self.runtime(context)
        async for event in runtime.astream(
            budget=budget or self.budget,
            max_iterations=max_iterations,
            request=request,
            invocation=invocation,
        ):
            yield event
        runs = runtime.last_stats.runs if runtime.last_stats else 0
        self._finish(context, runtime, runs)

    def _finish(self, context: Context, runtime: Runtime, runs: int) -> RunResult:
        result = RunResult(
            context,
            runs,
            runtime.outcome,
            trace_id=runtime.run_id,
            trace_store=self.trace_store,
            invocation=runtime.invocation,
        )
        self.last_result = result
        return result

    def close(self) -> None:
        """Close the sync runner and the trace store this app opened.

        A sync runner is shut down on its own loop after flushing a background
        tracer; a borrowed trace store stays open. ``RunConfig(traces="path")``
        and ``traces=True`` create an owned store.
        """
        try:
            self._shutdown_runner()
        finally:
            if self._owns_trace_store:
                self._owns_trace_store = False
                if self.trace_store is not None and hasattr(self.trace_store, "close"):
                    self.trace_store.close()

    def __del__(self) -> None:
        runner = getattr(self, "_runner", None)
        if runner is None:
            return
        self._runner = None
        self._runner_thread = None
        _close_runner_best_effort(runner)


class _ApplicationTool(Tool):
    """A `Tool` view of an `Application` (schema from seed/answer models)."""

    _args_validated_by_pydantic = True

    def __init__(
        self,
        app: Application,
        *,
        name: str | None,
        description: str | None,
        destructive: bool,
        retry: RetryPolicy | None,
        timeout: float | None,
    ):
        assert app.seed_type is not None and app.answer_type is not None
        self._app = app
        self._seed_type = app.seed_type
        self._answer_type = app.answer_type
        self.name = name or "pipeline"
        self.description = description or (
            f"Run the {self._seed_type.__name__} -> "
            f"{self._answer_type.__name__} pipeline"
        )
        self.destructive = destructive
        self.schema = self._seed_type.model_json_schema()
        self.retry = retry
        self.timeout = timeout

    async def execute(self, args: dict[str, Any]) -> ToolOutput:
        seed = self._seed_type.model_validate(args)
        result = await self._app.arun(seed)
        artifact = result.context.latest(self._answer_type)
        if artifact is None:
            return ToolOutput.failed(
                ToolError(
                    code="no_answer",
                    message=(
                        f"pipeline completed without a "
                        f"{self._answer_type.__name__} artifact"
                    ),
                )
            )
        data = artifact.data
        text = getattr(data, "text", "")
        return ToolOutput(
            data=data.model_dump(mode="json"),
            text=text if isinstance(text, str) else "",
        )


__all__ = ["Application"]
