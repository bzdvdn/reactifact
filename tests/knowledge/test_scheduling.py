from __future__ import annotations

import asyncio

from reactifact.knowledge import KnowledgeRefresher


def test_refresher_is_single_flight() -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        started = asyncio.Event()
        calls: list[int] = []

        async def refresh() -> int:
            calls.append(1)
            started.set()
            await gate.wait()
            return len(calls)

        refresher = KnowledgeRefresher(refresh)
        first = asyncio.create_task(refresher.refresh())
        await started.wait()

        second = asyncio.create_task(refresher.refresh())
        await asyncio.sleep(0)
        assert refresher.running is True
        assert len(calls) == 1

        gate.set()
        assert await first == 1
        assert await second == 2
        assert refresher.last_result == 2
        assert refresher.last_error is None

    asyncio.run(scenario())


def test_refresher_startup_and_interval_loop() -> None:
    async def scenario() -> None:
        calls: list[int] = []

        async def refresh() -> int:
            calls.append(1)
            return len(calls)

        refresher = KnowledgeRefresher(refresh, interval_seconds=0.005)
        refresher.start()
        assert refresher.scheduled is True
        await asyncio.sleep(0.03)
        await refresher.aclose()

        assert len(calls) >= 2
        assert refresher.last_result == len(calls)
        assert refresher.scheduled is False

    asyncio.run(scenario())


def test_refresher_records_a_failed_cycle() -> None:
    async def scenario() -> None:
        async def refresh() -> None:
            raise RuntimeError("boom")

        refresher = KnowledgeRefresher(refresh, interval_seconds=0)
        refresher.start()
        await asyncio.sleep(0.01)
        await refresher.aclose()
        assert refresher.last_error is not None
        assert "boom" in refresher.last_error

    asyncio.run(scenario())
