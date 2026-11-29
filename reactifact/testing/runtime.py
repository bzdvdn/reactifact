"""Small helpers for running bindings against a pre-seeded `Context`."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from ..context import Context
from ..invocation import Invocation
from ..runtime import Runtime


def run_bindings(
    context: Context,
    bindings: Any | Sequence[Any] | None = None,
    *,
    max_iterations: int = 100,
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    **runtime_kwargs: Any,
) -> Runtime:
    """Run explicit bindings on `context` once; returns the used `Runtime`.

    This is the test-friendly low-level path: seed a `Context` yourself, pass
    one `Binding` (or a sequence / raw agents through `bindings=`), and inspect
    the context/runtime after the turn. `Runtime` itself stays available as
    `reactifact.runtime.Runtime` for more control.
    """
    if bindings is not None and not isinstance(bindings, (list, tuple)):
        bindings = [bindings]
    runtime = Runtime(
        context,
        bindings=list(bindings) if bindings is not None else None,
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


async def arun_bindings(
    context: Context,
    bindings: Any | Sequence[Any] | None = None,
    *,
    max_iterations: int = 100,
    request: Mapping[str, Any] | None = None,
    invocation: Invocation | None = None,
    **runtime_kwargs: Any,
) -> Runtime:
    """Async form of `run_bindings`."""
    if bindings is not None and not isinstance(bindings, (list, tuple)):
        bindings = [bindings]
    runtime = Runtime(
        context,
        bindings=list(bindings) if bindings is not None else None,
        **runtime_kwargs,
    )
    await runtime.arun(
        max_iterations=max_iterations,
        request=request,
        invocation=invocation,
    )
    return runtime


__all__ = ["arun_bindings", "run_bindings"]
