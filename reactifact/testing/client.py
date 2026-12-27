"""In-memory clients for tests (FastAPI's `TestClient` analogue)."""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from ..application import Application
from ..resources import RuntimeResources
from ..runtime import RunResult

if TYPE_CHECKING:
    from ..chat import Chat, ChatEvent


class TestPipeline:
    """A copy of a `Pipeline`/`Application` with isolated overrides.

    Nothing touches the network by itself: pass a fake LLM through
    `override(LLMProvider, FakeLLM())` (or the pipeline's `llm=`). The trace
    store is SQLite `:memory:` so assertions can inspect spans after a run.
    """

    def __init__(self, source: Any, *, traces: bool = True) -> None:
        from ..flow import Flow

        app = (
            source
            if isinstance(source, Application)
            else source.compile()
            if isinstance(source, Flow)
            else Application(source)
        )
        if app.lifespan is not None:
            raise RuntimeError(
                "test_client does not run a lifespan; enter the app with "
                "`async with app:` instead"
            )
        self.app = copy.copy(app)
        self.app._overrides = dict(app._overrides)
        self.pipeline = self.app.pipeline
        self.traces: Any = None
        if traces:
            from ..tracing import Tracer, TraceStore

            self.traces = TraceStore(":memory:")
            self.app.trace_store = self.traces
            self.app.tracer = Tracer(store=self.traces, sample=app.trace_sample)

    def override(self, kind: type[Any], instance: Any) -> TestPipeline:
        self.app.override(kind, instance)
        return self

    def run(self, seed: Any, **kwargs: Any) -> RunResult:
        return self.app.run(seed, **kwargs)

    async def arun(self, seed: Any, **kwargs: Any) -> RunResult:
        return await self.app.arun(seed, **kwargs)

    def answer(self, seed: Any, **kwargs: Any) -> Any:
        return self.app.answer(seed, **kwargs)

    async def aanswer(self, seed: Any, **kwargs: Any) -> Any:
        return await self.app.aanswer(seed, **kwargs)

    @property
    def last_result(self) -> RunResult | None:
        return self.app.last_result

    @property
    def last_context(self) -> Any:
        return self.app.last_context

    def close(self) -> None:
        if self.traces is not None:
            self.traces.close()

    def __enter__(self) -> TestPipeline:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class TestChat:
    """A copy of a `Chat` with a fresh in-memory store and trace store.

    `chat = Chat(...); client = chat.test_client()` — turns in the client never
    touch the production sessions or traces. Pass a fake LLM when building the
    `Chat` (`llm=FakeLLM(...)`) or make `resources` a callable.
    """

    def __init__(self, chat: Chat, *, traces: bool = True):
        from ..checkpoints import InMemoryKVBackend
        from ..session import SessionStore

        if chat.lifespan is not None:
            raise RuntimeError(
                "test_client does not run a Chat lifespan; enter the chat with "
                "`async with chat:` instead"
            )
        self.chat = copy.copy(chat)
        self.chat._engine = copy.copy(chat._engine)
        self.chat._engine.store = SessionStore(InMemoryKVBackend())
        self.traces: Any = None
        if traces:
            from ..tracing import Tracer, TraceStore

            self.traces = TraceStore(":memory:")
            self.chat._engine._tracer = Tracer(
                store=self.traces, sample=chat.trace_sample
            )

    def override(self, kind: type[Any], instance: Any) -> TestChat:
        """Replace a typed resource in this client, like FastAPI's overrides."""
        resources = self.chat._engine._resources
        if isinstance(resources, RuntimeResources):
            resolved: Any = resources.with_overrides({kind: instance})
        elif callable(resources):
            original = resources

            def resolve(*args: Any, **kwargs: Any) -> RuntimeResources:
                return original(*args, **kwargs).with_overrides({kind: instance})

            resolved = resolve
        else:
            resolved = RuntimeResources().with_overrides({kind: instance})
        self.chat._engine._resources = resolved
        self.chat.resources = resolved
        return self

    async def invoke(
        self, text: str, session_id: str = "", **kwargs: Any
    ) -> dict[str, Any]:
        return await self.chat.invoke(text, session_id=session_id, **kwargs)

    async def answer(self, text: str, session_id: str = "", **kwargs: Any) -> Any:
        return await self.chat.answer(text, session_id=session_id, **kwargs)

    async def respond(
        self,
        session_id: str,
        question_id: str,
        answer: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return await self.chat.respond(session_id, question_id, answer, **kwargs)

    async def respond_stream(
        self,
        session_id: str,
        question_id: str,
        answer: Any,
        **kwargs: Any,
    ) -> AsyncIterator[ChatEvent]:
        async for event in self.chat.respond_stream(
            session_id, question_id, answer, **kwargs
        ):
            yield event

    async def stream(
        self, text: str, session_id: str = "", **kwargs: Any
    ) -> AsyncIterator[ChatEvent]:
        async for event in self.chat.stream(text, session_id=session_id, **kwargs):
            yield event

    async def history(self, session_id: str = "") -> dict[str, Any]:
        return await self.chat.history(session_id)

    @property
    def store(self) -> Any:
        return self.chat.store

    def close(self) -> None:
        if self.traces is not None:
            self.traces.close()

    def __enter__(self) -> TestChat:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


__all__ = ["TestChat", "TestPipeline"]
