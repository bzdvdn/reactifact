"""Shared helpers for building a public `Chat` in tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import BaseModel
from reactifact import Chat, RunConfig
from reactifact._pipeline import Pipeline
from reactifact.chat import ChatReply
from reactifact.session import SessionStore


def make_chat(
    *,
    store: SessionStore,
    agents: Sequence[Any] | None = None,
    pipeline: Any | None = None,
    user_message: type[BaseModel] | None = None,
    reply: Any | Mapping[str, Any] | ChatReply,
    answer_type: type[BaseModel] | None = None,
    config: RunConfig | None = None,
    budget: Any | None = None,
    max_concurrency: int | None = None,
    tracer: Any | None = None,
    isolate_errors: bool | None = None,
    on_agent_error: Any | None = None,
    resources: Any | None = None,
    **kwargs: Any,
) -> Chat:
    """Build the public `Chat` from the old engine-style arguments.

    Tests keep the low-level setup shape (`agents=`, `user_message=`) while
    the public `Chat` still requires a `Pipeline`. Runtime settings are folded
    into one `RunConfig`, matching the public API.
    """
    direct = {
        "budget": budget,
        "max_concurrency": max_concurrency,
        "tracer": tracer,
        "isolate_errors": isolate_errors,
        "on_agent_error": on_agent_error,
    }
    provided = {name: value for name, value in direct.items() if value is not None}
    if config is not None and provided:
        raise TypeError(
            "make_chat: pass runtime settings via config= or as direct arguments, "
            f"not both ({', '.join(provided)})"
        )
    if config is None and provided:
        config = RunConfig(**provided)
    if resources is not None:
        config = replace(config or RunConfig(), resources=resources)
    if pipeline is None:
        if agents is None or user_message is None:
            raise TypeError("make_chat requires agents= and user_message=")
        built = Pipeline(seed_type=user_message, answer_type=answer_type)
        built.mount(list(agents))
        pipeline = built
        kwargs.setdefault("validate", False)
    return Chat(
        pipeline=pipeline,
        store=store,
        reply=reply,
        config=config,
        **kwargs,
    )
