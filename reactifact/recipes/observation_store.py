"""ObservationStore recipe: keep full tool results outside the prompt.

Large tool/MCP outputs are useful for audit and follow-up reads but expensive
to feed back into every model round. This recipe pairs:

- `ObservationStore` — a tiny protocol (sync or async) with `put(observation)`
  and `get(observation_id)`;
- `InMemoryObservationStore` — a zero-config reference implementation;
- `ObservationStoreCompactor` — a `ToolLoop.compact_history` hook that stores
  observations and replaces older tool messages with `obs://<id>` plus a
  summary;
- `make_observation_read_tool` — an optional tool the model can call to read
  the full stored output by id with `offset`/`limit` pagination.

Nothing here is hard-coded into core `ToolLoop`; compose it through hooks.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, runtime_checkable

from ..context_builder import HeuristicTokenCounter, TokenCounter
from ..tools import FunctionTool, Tool, ToolError, ToolOutput
from ..tools.loop.models import ToolObservation


@runtime_checkable
class ObservationStore(Protocol):
    """Minimal storage boundary for full `ToolObservation`s.

    Methods may be synchronous or return awaitables; the recipe awaits them
    when needed, so an in-memory dict, JSON file, Redis or SQL backend all fit.
    """

    def put(self, observation: ToolObservation) -> str | Awaitable[str]: ...

    def get(
        self, observation_id: str
    ) -> ToolObservation | None | Awaitable[ToolObservation | None]: ...


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class InMemoryObservationStore:
    """Reference in-process `ObservationStore` (no persistence across restarts)."""

    def __init__(self) -> None:
        self._items: dict[str, ToolObservation] = {}

    def put(self, observation: ToolObservation) -> str:
        obs_id = uuid.uuid4().hex
        self._items[obs_id] = observation
        return obs_id

    def get(self, observation_id: str) -> ToolObservation | None:
        return self._items.get(observation_id)

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, observation_id: object) -> bool:
        return isinstance(observation_id, str) and observation_id in self._items

    def clear(self) -> None:
        self._items.clear()


def _default_summary(observation: ToolObservation) -> str:
    content = observation.model_output or observation.output or observation.error
    excerpt = content[:240]
    suffix = "…" if len(content) > len(excerpt) else ""
    return f"{observation.name}: {excerpt}{suffix}"


class ObservationStoreCompactor:
    """`ToolLoop.compact_history` policy backed by an `ObservationStore`.

    Older tool messages are replaced with ``obs://<id> — <summary>`` while the
    latest `keep_recent` tool messages stay inline. `save_all=True` also stores
    every observation eagerly (including recent ones) so a read tool can fetch
    them immediately; with `save_all=False` only folded observations are put.
    With `max_tokens=` set, the inline recent window is additionally capped by
    an estimated token budget (`token_counter=`, default
    `HeuristicTokenCounter`); the newest inline tool message is always kept so
    the model still sees the latest result.

    ```python
    store = InMemoryObservationStore()
    compactor = ObservationStoreCompactor(store, keep_recent=1)

    class StoredLoop(ToolLoop):
        async def compact_history(self, history, observations, round_no):
            await compactor(history, observations, round_no)
    ```
    """

    def __init__(
        self,
        store: ObservationStore,
        *,
        keep_recent: int = 1,
        prefix: str = "obs://",
        summary: Callable[[ToolObservation], str] | None = None,
        save_all: bool = True,
        max_tokens: int | None = None,
        token_counter: TokenCounter | None = None,
    ) -> None:
        if keep_recent < 0:
            raise ValueError("ObservationStoreCompactor: keep_recent must be >= 0")
        if max_tokens is not None and max_tokens < 1:
            raise ValueError(
                "ObservationStoreCompactor: max_tokens must be >= 1 or None"
            )
        self.store = store
        self.keep_recent = keep_recent
        self.prefix = prefix
        self._summary = summary or _default_summary
        self._save_all = save_all
        self.max_tokens = max_tokens
        self.token_counter = token_counter or HeuristicTokenCounter()
        # Hold the observation next to the id so a recycled `id()` after GC
        # can never map a new observation to an old stored id.
        self._ids: dict[int, tuple[ToolObservation, str]] = {}

    async def _id_for(self, observation: ToolObservation) -> str:
        key = id(observation)
        existing = self._ids.get(key)
        if existing is not None and existing[0] is observation:
            return existing[1]
        obs_id = str(await _maybe_await(self.store.put(observation)))
        self._ids[key] = (observation, obs_id)
        return obs_id

    async def __call__(
        self,
        history: list[dict[str, Any]],
        observations: Sequence[ToolObservation],
        round_no: int,
    ) -> None:
        del round_no
        if self._save_all:
            for observation in observations:
                await self._id_for(observation)
        by_call = {obs.call.id: obs for obs in observations if obs.call.id}
        tool_messages: dict[str, dict[str, Any]] = {}
        for message in history:
            if message.get("role") == "tool":
                tool_messages[str(message.get("tool_call_id") or "")] = message
        recent_observations = (
            list(observations[-self.keep_recent :]) if self.keep_recent else []
        )
        if self.max_tokens is not None and recent_observations:
            kept_recent: list[ToolObservation] = []
            used = 0
            for observation in reversed(recent_observations):
                candidate = tool_messages.get(str(observation.call.id))
                content = str(candidate.get("content") or "") if candidate else ""
                cost = self.token_counter.count(content) if content else 0
                if kept_recent and used + cost > self.max_tokens:
                    break
                kept_recent.append(observation)
                used += cost
            recent_observations = list(reversed(kept_recent))
        recent = {id(obs) for obs in recent_observations}
        for message in history:
            if message.get("role") != "tool":
                continue
            call_id = str(message.get("tool_call_id") or "")
            matched = by_call.get(call_id)
            if matched is None or id(matched) in recent:
                continue
            content = str(message.get("content") or "")
            if content.startswith(self.prefix):
                continue
            obs_id = await self._id_for(matched)
            summary = self._summary(matched)
            message["content"] = (
                f"{self.prefix}{obs_id} — {summary} "
                "(full result stored; read with read_observation if needed)"
            )


def make_observation_read_tool(
    store: ObservationStore,
    *,
    name: str = "read_observation",
    max_chars: int = 4000,
    description: str | None = None,
) -> Tool:
    """Builds a paged read tool over an `ObservationStore`.

    Arguments are `observation_id`, `offset=0` and `limit=max_chars`; the tool
    returns the slice plus pagination metadata in `ToolOutput.data` and a
    structured `NOT_FOUND` error for unknown ids.
    """
    if max_chars < 1:
        raise ValueError("make_observation_read_tool: max_chars must be >= 1")

    async def read_observation(
        observation_id: str,
        offset: int = 0,
        limit: int = max_chars,
    ) -> ToolOutput:
        observation: ToolObservation | None = await _maybe_await(
            store.get(observation_id)
        )
        if observation is None:
            message = f"unknown observation: {observation_id!r}"
            return ToolOutput(
                error=message,
                error_info=ToolError(
                    code="NOT_FOUND", message=message, retryable=False
                ),
            )
        content = observation.output or observation.model_output or observation.error
        total = len(content)
        start = max(0, int(offset))
        size = max(1, min(int(limit), max_chars))
        if start >= total:
            chunk = ""
            next_offset = None
        else:
            chunk = content[start : start + size]
            next_offset = start + len(chunk) if start + len(chunk) < total else None
        return ToolOutput(
            text=chunk,
            data={
                "observation_id": observation_id,
                "tool": observation.name,
                "offset": start,
                "limit": size,
                "total_chars": total,
                "next_offset": next_offset,
                "error": observation.error,
            },
        )

    return FunctionTool(
        read_observation,
        name=name,
        description=description
        or "Read a stored tool observation by id, with offset/limit pagination.",
    )


__all__ = [
    "InMemoryObservationStore",
    "ObservationStore",
    "ObservationStoreCompactor",
    "make_observation_read_tool",
]
