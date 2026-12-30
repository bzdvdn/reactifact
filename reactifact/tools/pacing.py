"""Tool pacing: global concurrency cap, token-bucket rate limits and circuits.

`ToolPacing` is an opt-in companion for `ToolLoop` (`tool_pacing=`). It bounds
how many tool calls run concurrently, optionally rate-limits calls (globally
or per tool name), and opens a per-tool circuit breaker after repeated failed
executions instead of hammering a failing dependency.

All state is scoped to the running event loop; a configured pacing object can
be reused by concurrent loops (each loop gets its own semaphores and breaker
state). Plain counting/clock helpers (`ToolRateLimit`, `CircuitBreakerPolicy`)
are deterministic with injectable `clock`/`sleep` seams for tests.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

Sleep = Callable[[float], Awaitable[None]]


class ToolRateLimit:
    """Token-bucket rate limit (`rate_per_second`, bounded `burst`).

    `acquire()` waits until one token is available. The bucket is per event
    loop (asyncio locks are loop-bound), so a rate limit object can be shared
    safely across loop lifecycles in tests/servers.
    """

    def __init__(
        self,
        rate_per_second: float,
        *,
        burst: int = 1,
        clock: Callable[[], float] | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("ToolRateLimit.rate_per_second must be > 0")
        if burst < 1:
            raise ValueError("ToolRateLimit.burst must be >= 1")
        self.rate_per_second = float(rate_per_second)
        self.burst = int(burst)
        self._clock = clock or time.monotonic
        self._sleep = sleep
        self._states: weakref.WeakKeyDictionary[Any, _BucketState] = (
            weakref.WeakKeyDictionary()
        )

    def _state(self) -> _BucketState:
        loop = asyncio.get_running_loop()
        state = self._states.get(loop)
        if state is None:
            state = _BucketState()
            self._states[loop] = state
        return state

    async def acquire(self) -> None:
        state = self._state()
        sleep = self._sleep or asyncio.sleep
        async with state.lock:
            while True:
                now = self._clock()
                if state.updated_at is None:
                    state.updated_at = now
                    state.tokens = float(self.burst)
                else:
                    elapsed = max(0.0, now - state.updated_at)
                    state.tokens = min(
                        float(self.burst),
                        state.tokens + elapsed * self.rate_per_second,
                    )
                    state.updated_at = now
                if state.tokens >= 1.0:
                    state.tokens -= 1.0
                    return
                wait = (1.0 - state.tokens) / self.rate_per_second
                await sleep(wait)


@dataclass
class _BucketState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tokens: float = 0.0
    updated_at: float | None = None


@dataclass(frozen=True)
class CircuitBreakerPolicy:
    """Per-tool breaker: open after `failure_threshold` consecutive failures."""

    failure_threshold: int = 5
    cooldown_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("CircuitBreakerPolicy.failure_threshold must be >= 1")
        if self.cooldown_seconds < 0:
            raise ValueError("CircuitBreakerPolicy.cooldown_seconds must be >= 0")


@dataclass
class _BreakerState:
    failures: int = 0
    opened_at: float | None = None
    half_open: bool = False


class ToolPacing:
    """Concurrency/rate/circuit policy passed to `ToolLoop(tool_pacing=...)`.

    - `max_concurrent`: maximum tool calls running at once across a loop's
      parallel batches;
    - `rate_limit`: global `ToolRateLimit` applied before every attempt;
    - `per_tool_rate_limits`: `{tool_name: ToolRateLimit}` overrides/additions;
    - `circuit_breaker`: `CircuitBreakerPolicy`; while open, calls to that tool
      return a `CIRCUIT_OPEN` observation without executing, and after
      `cooldown_seconds` one half-open trial is allowed (success closes the
      circuit, failure reopens it).
    """

    def __init__(
        self,
        *,
        max_concurrent: int | None = None,
        rate_limit: ToolRateLimit | None = None,
        per_tool_rate_limits: Mapping[str, ToolRateLimit] | None = None,
        circuit_breaker: CircuitBreakerPolicy | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_concurrent is not None and max_concurrent < 1:
            raise ValueError("ToolPacing.max_concurrent must be >= 1 or None")
        self.max_concurrent = max_concurrent
        self.rate_limit = rate_limit
        self.per_tool_rate_limits = dict(per_tool_rate_limits or {})
        self.circuit_breaker = circuit_breaker
        self._clock = clock or time.monotonic
        self._semaphores: weakref.WeakKeyDictionary[Any, asyncio.Semaphore] = (
            weakref.WeakKeyDictionary()
        )
        self._breakers: weakref.WeakKeyDictionary[Any, dict[str, _BreakerState]] = (
            weakref.WeakKeyDictionary()
        )

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        semaphore = self._semaphores.get(loop)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self.max_concurrent or 1)
            self._semaphores[loop] = semaphore
        return semaphore

    def _breaker_states(self) -> dict[str, _BreakerState]:
        loop = asyncio.get_running_loop()
        states = self._breakers.get(loop)
        if states is None:
            states = {}
            self._breakers[loop] = states
        return states

    def blocked_reason(self, tool_name: str) -> str | None:
        """Reason string when the tool's breaker is open, else `None`."""
        policy = self.circuit_breaker
        if policy is None:
            return None
        state = self._breaker_states().setdefault(tool_name, _BreakerState())
        if state.opened_at is None:
            return None
        elapsed = self._clock() - state.opened_at
        if elapsed >= policy.cooldown_seconds:
            state.half_open = True
            state.opened_at = None
            return None
        remaining = max(0.0, policy.cooldown_seconds - elapsed)
        return (
            f"CIRCUIT_OPEN: tool '{tool_name}' circuit breaker open after "
            f"{state.failures} failure(s); retry in {remaining:.1f}s"
        )

    def record(self, tool_name: str, *, ok: bool) -> None:
        """Record one execution outcome for the tool's breaker."""
        policy = self.circuit_breaker
        if policy is None:
            return
        state = self._breaker_states().setdefault(tool_name, _BreakerState())
        if ok:
            state.failures = 0
            state.opened_at = None
            state.half_open = False
            return
        state.failures += 1
        if state.half_open or state.failures >= policy.failure_threshold:
            state.opened_at = self._clock()
            state.half_open = False

    @asynccontextmanager
    async def slot(self, tool_name: str) -> AsyncIterator[None]:
        """Acquire rate limits and a concurrency slot around one attempt."""
        if self.rate_limit is not None:
            await self.rate_limit.acquire()
        tool_limit = self.per_tool_rate_limits.get(tool_name)
        if tool_limit is not None:
            await tool_limit.acquire()
        if self.max_concurrent is None:
            yield
            return
        async with self._semaphore():
            yield


__all__ = ["CircuitBreakerPolicy", "ToolPacing", "ToolRateLimit"]
