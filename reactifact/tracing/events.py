"""In-process change events for live trace dashboards (SSE)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TraceEvent:
    """One store change notification delivered to SSE subscribers."""

    kind: str
    cursor: int = 0
    scope: str = ""
    session_id: str = ""
    run_id: str = ""
    marker_id: str = ""
    tag: str = ""
    run_ids: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "cursor": self.cursor,
            "scope": self.scope,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "marker_id": self.marker_id,
            "tag": self.tag,
            "run_ids": list(self.run_ids),
        }


class TraceEventBus:
    """Fan-out event bus with monotonic cursors and bounded subscriber queues."""

    def __init__(self, *, max_queue: int = 256) -> None:
        self._max_queue = max(1, int(max_queue))
        self._cursor = 0
        self._subscribers: set[asyncio.Queue[TraceEvent]] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(
        self,
        kind: str,
        *,
        scope: str = "",
        session_id: str = "",
        run_id: str = "",
        marker_id: str = "",
        tag: str = "",
        run_ids: tuple[str, ...] = (),
    ) -> TraceEvent:
        self._cursor += 1
        event = TraceEvent(
            kind=kind,
            cursor=self._cursor,
            scope=scope,
            session_id=session_id,
            run_id=run_id,
            marker_id=marker_id,
            tag=tag,
            run_ids=tuple(run_ids),
        )
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)
        return event

    async def subscribe(self) -> AsyncIterator[TraceEvent]:
        """Yield events until the consumer cancels/closes the generator."""
        queue: asyncio.Queue[TraceEvent] = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscribers.discard(queue)


__all__ = ["TraceEvent", "TraceEventBus"]
