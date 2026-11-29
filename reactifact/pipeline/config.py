"""`RunConfig`: runtime settings for a compiled pipeline."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..agent import Agent
from ..budget import Budget
from ..events import Event
from ..providers import LLMProvider
from ..resources import RuntimeResources


@dataclass
class RunConfig:
    """Runtime settings for `CompiledPipeline`.

    `Pipeline` owns the definition; this object owns resources and execution
    policy. All fields are optional and fall back to `Runtime` defaults.

    The turn strategy is derived from the pipeline (`StagedSchedule` when it
    declares stages, `ReactiveSchedule` otherwise); it is not a run setting.
    `Runtime.scheduler` remains the adaptive work-ordering policy.
    """

    resources: RuntimeResources | None = None
    llm: LLMProvider | None = None
    budget: Budget | None = None
    tracer: Any = None
    max_concurrency: int | None = None
    isolate_errors: bool | None = None
    on_agent_error: Callable[[Agent, Event, BaseException], None] | None = None
    lifespan: Callable[[], AbstractAsyncContextManager[RuntimeResources]] | None = None
    traces: bool | str | Path | Any | None = None
    trace_sample: Any = None


__all__ = ["RunConfig"]
