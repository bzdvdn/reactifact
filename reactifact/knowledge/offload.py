"""Offload policy — run blocking work without stalling the caller's loop.

Knowledge ingest mixes three kinds of work:

- async orchestration (the pipeline itself);
- blocking SDK calls (S3/GCS/Azure, SQLite);
- CPU-bound parsing (PDF, DOCX, XLSX, PPTX, XML).

The first must stay on the caller's event loop. The other two must not: a
FastAPI request handler that awaits a 200-page PDF parse otherwise freezes every
other request. `OffloadPolicy` names where each kind runs, and the helpers here
are the single place that turns that policy into an executor call.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar

T = TypeVar("T")


class OffloadMode(StrEnum):
    """Where a blocking call runs.

    `INLINE` is for callers that already isolated the work in their own
    process/thread (a Celery prefork worker, a CLI, a test). It keeps the call
    on the current loop, so it is opt-in by design.
    """

    INLINE = "inline"
    THREAD = "thread"
    PROCESS = "process"


DEFAULT_IO_OFFLOAD = OffloadMode.THREAD
DEFAULT_PARSER_OFFLOAD = OffloadMode.THREAD

_process_pool: ProcessPoolExecutor | None = None


@dataclass(frozen=True, slots=True)
class OffloadPolicy:
    """Where sync I/O and parsers run for one pipeline."""

    io: OffloadMode = DEFAULT_IO_OFFLOAD
    parsers: OffloadMode = DEFAULT_PARSER_OFFLOAD
    timeout: float | None = None
    max_workers: int | None = None

    def __post_init__(self) -> None:
        # Accept plain strings for convenience, but store enums so callers can
        # rely on identity checks and never need to remember the literals.
        object.__setattr__(self, "io", OffloadMode(self.io))
        object.__setattr__(self, "parsers", OffloadMode(self.parsers))
        if self.timeout is not None and self.timeout <= 0:
            raise ValueError("OffloadPolicy.timeout must be > 0")
        if self.max_workers is not None and self.max_workers < 1:
            raise ValueError("OffloadPolicy.max_workers must be >= 1")


def _process_executor(max_workers: int | None = None) -> ProcessPoolExecutor:
    global _process_pool
    if _process_pool is None:
        _process_pool = ProcessPoolExecutor(max_workers=max_workers)
    return _process_pool


async def run_blocking(
    fn: Callable[..., T],
    *args: Any,
    timeout: float | None = None,
    **kwargs: Any,
) -> T:
    """Run a sync function in a worker thread (contextvars are copied)."""
    call = functools.partial(fn, *args, **kwargs)
    if timeout is None:
        return await asyncio.to_thread(call)
    return await asyncio.wait_for(asyncio.to_thread(call), timeout)


async def run_cpu(
    fn: Callable[..., T],
    *args: Any,
    timeout: float | None = None,
    max_workers: int | None = None,
    **kwargs: Any,
) -> T:
    """Run a picklable sync function in a process pool (true parallelism).

    Process tasks cannot be interrupted once started; `timeout` only abandons
    the result. Use it for CPU-bound parsers, not for tiny calls.
    """
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    future = loop.run_in_executor(_process_executor(max_workers), call)
    if timeout is None:
        return await future
    return await asyncio.wait_for(future, timeout)


async def run_with(
    mode: OffloadMode,
    fn: Callable[..., T],
    *args: Any,
    timeout: float | None = None,
    max_workers: int | None = None,
    **kwargs: Any,
) -> T:
    """Dispatch to inline, thread or process according to `mode`."""
    if mode is OffloadMode.INLINE:
        return fn(*args, **kwargs)
    if mode is OffloadMode.PROCESS:
        return await run_cpu(
            fn,
            *args,
            timeout=timeout,
            max_workers=max_workers,
            **kwargs,
        )
    return await run_blocking(fn, *args, timeout=timeout, **kwargs)


__all__ = [
    "DEFAULT_IO_OFFLOAD",
    "DEFAULT_PARSER_OFFLOAD",
    "OffloadMode",
    "OffloadPolicy",
    "run_blocking",
    "run_cpu",
    "run_with",
]
