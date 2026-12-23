"""ObservationStore recipe: fold full tool results and page them back."""

from __future__ import annotations

import asyncio
from typing import Any

from reactifact.recipes import (
    InMemoryObservationStore,
    ObservationStore,
    ObservationStoreCompactor,
    make_observation_read_tool,
)
from reactifact.tools.loop.models import ToolObservation
from reactifact.tools.native import ToolCall


def _observation(call_id: str, name: str, output: str) -> ToolObservation:
    return ToolObservation(
        call=ToolCall(id=call_id, name=name, args={}),
        output=output,
        model_output=output,
    )


def test_in_memory_store_put_get_and_protocol() -> None:
    store = InMemoryObservationStore()
    assert isinstance(store, ObservationStore)
    obs = _observation("1", "search", "hello")
    obs_id = store.put(obs)
    assert store.get(obs_id) is obs
    assert obs_id in store
    assert len(store) == 1
    assert store.get("missing") is None
    store.clear()
    assert len(store) == 0


def test_compactor_folds_older_observations_and_keeps_recent() -> None:
    store = InMemoryObservationStore()
    compactor = ObservationStoreCompactor(
        store,
        keep_recent=1,
        summary=lambda obs: f"{obs.name}:{len(obs.output)}",
    )
    observations = [
        _observation("1", "search", "a" * 100),
        _observation("2", "search", "b" * 100),
    ]
    history: list[dict[str, Any]] = [
        {"role": "tool", "tool_call_id": "1", "content": "a" * 100},
        {"role": "tool", "tool_call_id": "2", "content": "b" * 100},
    ]
    asyncio.run(compactor(history, observations, 2))

    assert len(store) == 2  # save_all=True stores recent observations too
    folded = history[0]["content"]
    assert folded.startswith("obs://")
    assert "search:100" in folded
    assert history[1]["content"] == "b" * 100

    # Running again is idempotent for already-folded messages.
    asyncio.run(compactor(history, observations, 2))
    assert history[0]["content"] == folded

    read_tool = make_observation_read_tool(store, max_chars=10)
    obs_id = folded.split()[0].removeprefix("obs://")
    first = asyncio.run(
        read_tool.execute({"observation_id": obs_id, "offset": 0, "limit": 4})
    )
    assert first.text == "a" * 4
    assert first.data["total_chars"] == 100
    assert first.data["next_offset"] == 4

    last = asyncio.run(
        read_tool.execute({"observation_id": obs_id, "offset": 98, "limit": 4})
    )
    assert last.text == "aa"
    assert last.data["next_offset"] is None

    missing = asyncio.run(read_tool.execute({"observation_id": "nope"}))
    assert missing.error.startswith("unknown observation")
    assert missing.error_info is not None and missing.error_info.code == "NOT_FOUND"


def test_compactor_keep_recent_zero_async_store_and_save_all_false() -> None:
    class AsyncStore:
        def __init__(self) -> None:
            self.items: dict[str, ToolObservation] = {}
            self.counter = 0

        async def put(self, observation: ToolObservation) -> str:
            await asyncio.sleep(0)
            self.counter += 1
            obs_id = f"id-{self.counter}"
            self.items[obs_id] = observation
            return obs_id

        async def get(self, observation_id: str) -> ToolObservation | None:
            await asyncio.sleep(0)
            return self.items.get(observation_id)

    store = AsyncStore()
    assert isinstance(store, ObservationStore)
    compactor = ObservationStoreCompactor(
        store, keep_recent=0, prefix="stored://", save_all=False
    )
    observation = _observation("1", "fetch", "x" * 50)
    history: list[dict[str, Any]] = [
        {"role": "tool", "tool_call_id": "1", "content": "x" * 50}
    ]
    asyncio.run(compactor(history, [observation], 1))
    assert store.counter == 1
    assert history[0]["content"].startswith("stored://id-1")

    read_tool = make_observation_read_tool(store, max_chars=20)
    out = asyncio.run(read_tool.execute({"observation_id": "id-1"}))
    assert out.text == "x" * 20
    assert out.data["next_offset"] == 20


def test_compactor_validation() -> None:
    try:
        ObservationStoreCompactor(InMemoryObservationStore(), keep_recent=-1)
    except ValueError as exc:
        assert "keep_recent" in str(exc)
    else:
        raise AssertionError("expected ValueError")
    try:
        make_observation_read_tool(InMemoryObservationStore(), max_chars=0)
    except ValueError as exc:
        assert "max_chars" in str(exc)
    else:
        raise AssertionError("expected ValueError")
