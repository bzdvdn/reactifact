"""The `quick.chat_agent` entry point: a configured `Chat` facade."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..application import Application
from ..budget import Budget
from ..chat import Chat
from ..checkpoints import FileKVBackend, InMemoryKVBackend
from ..config import RunConfig
from ..context import Context
from ..pipeline import PipelineDefinition
from ..providers import LLMProvider, from_env
from ..resources import RuntimeResources
from ..runtime import Dispatcher, DispatchErrorHandler
from ..session import SessionStore


def _as_store(store: SessionStore | str | Path | None) -> SessionStore:
    if store is None:
        return SessionStore(InMemoryKVBackend())
    if isinstance(store, SessionStore):
        return store
    return SessionStore(FileKVBackend(str(store)))


def _default_reply(
    user_message: type[BaseModel],
) -> Callable[[Context, str], dict[str, Any]]:
    def reply(ctx: Context, msg_id: str) -> dict[str, Any]:
        for artifact in sorted(
            ctx.list_artifacts(), key=lambda a: a.created_at, reverse=True
        ):
            if isinstance(artifact.data, user_message):
                continue
            text = getattr(artifact.data, "text", None)
            if isinstance(text, str) and text:
                return {"reply": text}
        return {"reply": ""}

    return reply


def chat_agent(
    pipeline: PipelineDefinition | Application,
    *,
    store: SessionStore | str | Path | None = None,
    reply: Callable[[Context, str], dict[str, Any]] | None = None,
    llm: LLMProvider | None = None,
    resources: RuntimeResources | Callable[..., RuntimeResources] | None = None,
    budget: Budget | None = None,
    tracer: Any = None,
    dispatcher: Dispatcher | None = None,
    on_dispatch_error: DispatchErrorHandler | None = None,
) -> Chat:
    """A configured `Chat` over a `Pipeline`/`Application`.

    `store` may be a `SessionStore`, a directory path (`FileKVBackend`), or
    `None` for a process-local in-memory store (handy for tests/notebooks; use a
    path for anything that must survive a restart). `reply` defaults to "the
    latest artifact with non-empty `text` that isn't the pipeline's seed
    message" — pass your own for a richer payload.

    `llm=` is your provider (`from_env()`, `openai_llm(...)`, …) — same as the
    other `quick` entry points. It's only used when `resources=` is omitted:
    pass `resources=` instead to own the full `RuntimeResources` (extra sources,
    a per-turn callable, …). The provider instance is shared across turns, not
    closed by the assistant. A `Application` contributes its config;
    `llm=`/`resources=`/`budget=`/`tracer=` replace those fields and keep the
    rest (tracer, traces, lifespan, concurrency).
    """
    definition = pipeline.pipeline if isinstance(pipeline, Application) else pipeline
    if reply is None:
        if definition.seed_type is None:
            raise TypeError(
                "chat_agent default reply requires pipeline.seed_type; pass reply="
            )
        reply = _default_reply(definition.seed_type)
    if isinstance(pipeline, Application):
        # Merge explicit overrides into the app's config instead of replacing it.
        overrides: dict[str, Any] = {}
        if resources is not None:
            overrides["resources"] = resources
        elif llm is not None:
            base_resources = (pipeline.config or RunConfig()).resources
            if isinstance(base_resources, RuntimeResources):
                base_resources = copy.copy(base_resources)
                base_resources.llm = llm
            else:
                base_resources = RuntimeResources(llm=llm)
            overrides["resources"] = base_resources
        if budget is not None:
            overrides["budget"] = budget
        if tracer is not None:
            overrides["tracer"] = tracer
        config = (
            replace(pipeline.config or RunConfig(), **overrides) if overrides else None
        )
        app_trace_store = pipeline.trace_store
    else:
        if resources is None:
            resources = RuntimeResources(llm=llm if llm is not None else from_env())
        settings: dict[str, Any] = {"resources": resources}
        if budget is not None:
            settings["budget"] = budget
        if tracer is not None:
            settings["tracer"] = tracer
        config = RunConfig(**settings)
        app_trace_store = None
    return Chat(
        pipeline=pipeline,
        store=_as_store(store),
        reply=reply,
        trace_store=app_trace_store,
        config=config,
        dispatcher=dispatcher,
        on_dispatch_error=on_dispatch_error,
    )


__all__ = ["chat_agent"]
