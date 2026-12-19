"""Single-flight background refresh for an in-process knowledge app.

The CLI (`--cron`) and a queue are the right tools for a fleet. A small
FastAPI process often needs only "refresh on startup, then every N minutes"
without a broker. `KnowledgeRefresher` wraps any async refresh callable with one
in-flight run, a startup run and a periodic loop; it never claims to be HA —
the job ledger still prevents two processes from running one source.

    refresher = KnowledgeRefresher(
        lambda: asyncio.to_thread(run_specs_sync, specs, registry, ledger=ledger),
        interval_seconds=600,
    )
    refresher.start()
    ...
    await refresher.aclose()
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from ..logging import get_logger

logger = get_logger(__name__)

RefreshFn = Callable[[], Awaitable[Any]]


class KnowledgeRefresher:
    """One in-flight refresh + optional startup/interval loop."""

    def __init__(
        self,
        refresh: RefreshFn,
        *,
        interval_seconds: float = 0.0,
        run_on_start: bool = True,
    ) -> None:
        if interval_seconds < 0:
            raise ValueError("interval_seconds must be >= 0")
        self._refresh = refresh
        self.interval_seconds = interval_seconds
        self.run_on_start = run_on_start
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self.last_result: Any = None
        self.last_error: str | None = None

    @property
    def running(self) -> bool:
        """Whether a refresh call is currently in flight."""
        return self._lock.locked()

    @property
    def scheduled(self) -> bool:
        """Whether the periodic loop task is active."""
        return self._task is not None and not self._task.done()

    async def refresh(self) -> Any:
        """Run one refresh, waiting for an in-flight one to finish first."""
        async with self._lock:
            result = await self._refresh()
            self.last_result = result
            self.last_error = None
            return result

    def start(self) -> None:
        """Start the loop when enabled. Call inside a running event loop."""
        if self.scheduled:
            return
        if not self.run_on_start and self.interval_seconds <= 0:
            return
        self._task = asyncio.create_task(self._loop(), name="knowledge-refresh")

    async def aclose(self) -> None:
        """Stop the loop; it does not close the pipelines/resources it calls."""
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        if self.run_on_start:
            await self._safe_refresh("startup")
        if self.interval_seconds <= 0:
            return
        while True:
            await asyncio.sleep(self.interval_seconds)
            await self._safe_refresh("interval")

    async def _safe_refresh(self, trigger: str) -> None:
        try:
            result = await self.refresh()
            logger.info("knowledge refresh (%s): %r", trigger, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — one cycle must not kill the app
            self.last_error = str(exc)
            logger.exception("knowledge refresh (%s) failed: %s", trigger, exc)


__all__ = ["KnowledgeRefresher", "RefreshFn"]
