"""Small helpers for running agents against a pre-seeded `Context`."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from ..context import Context
from ..invocation import Invocation
from ..runtime import Runtime


def run_agents(
    context: Context,
    agents: Any | Sequence[Any] | None = None,
    *,
    max_iterations: int = 100,
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    **runtime_kwargs: Any,
) -> Runtime:
    """Run explicit agents on `context` once; returns the used `Runtime`.

    This is the test-friendly low-level path: seed a `Context` yourself, pass
    one `Agent` (or a sequence / raw agents through `agents=`), and inspect
    the context/runtime after the turn. `Runtime` itself stays available as
    `reactifact.runtime.Runtime` for more control.
    """
    if agents is not None and not isinstance(agents, (list, tuple)):
        agents = [agents]
    runtime = Runtime(
        context,
        agents=list(agents) if agents is not None else None,
        **runtime_kwargs,
    )
    asyncio.run(
        runtime.arun(
            max_iterations=max_iterations,
            request=request,
            invocation=invocation,
        )
    )
    return runtime


async def arun_agents(
    context: Context,
    agents: Any | Sequence[Any] | None = None,
    *,
    max_iterations: int = 100,
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    **runtime_kwargs: Any,
) -> Runtime:
    """Async form of `run_agents`."""
    if agents is not None and not isinstance(agents, (list, tuple)):
        agents = [agents]
    runtime = Runtime(
        context,
        agents=list(agents) if agents is not None else None,
        **runtime_kwargs,
    )
    await runtime.arun(
        max_iterations=max_iterations,
        request=request,
        invocation=invocation,
    )
    return runtime


__all__ = ["arun_agents", "run_agents"]
