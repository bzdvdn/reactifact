from __future__ import annotations

import asyncio
import time

import pytest
from reactifact.knowledge import OffloadMode, OffloadPolicy, run_with


def test_policy_coerces_string_values() -> None:
    policy = OffloadPolicy(io="thread", parsers="process", timeout=5)
    assert policy.io is OffloadMode.THREAD
    assert policy.parsers is OffloadMode.PROCESS


def test_policy_rejects_invalid_values() -> None:
    with pytest.raises(ValueError):
        OffloadPolicy(timeout=0)
    with pytest.raises(ValueError):
        OffloadPolicy(max_workers=0)
    with pytest.raises(ValueError):
        OffloadPolicy(io="bogus")


def test_thread_offload_keeps_the_caller_loop_responsive() -> None:
    async def main() -> tuple[int, int]:
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.005)
                ticks += 1

        task = asyncio.create_task(ticker())
        result = await run_with(OffloadMode.THREAD, time.sleep, 0.1)
        assert result is None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return ticks

    ticks = asyncio.run(main())
    # A blocking sleep inline would leave the loop with ~0 ticks.
    assert ticks >= 10


def test_inline_mode_runs_on_the_current_thread() -> None:
    async def main() -> tuple[int, int]:
        return 1, await run_with(OffloadMode.INLINE, lambda: 2)

    assert asyncio.run(main()) == (1, 2)


def test_pipeline_accepts_an_offload_policy(tmp_path) -> None:
    from reactifact.knowledge import (
        FilesystemConnector,
        HashEmbedder,
        KnowledgePipeline,
        MemoryIndex,
    )

    root = tmp_path / "docs"
    root.mkdir()
    (root / "a.md").write_text("# A\n\ntext", encoding="utf-8")
    policy = OffloadPolicy(parsers=OffloadMode.INLINE)
    pipeline = KnowledgePipeline(
        FilesystemConnector(root),
        embedder=HashEmbedder(),
        index=MemoryIndex(),
        offload=policy,
    )
    assert pipeline.offload.parsers is OffloadMode.INLINE
    assert pipeline.extractor.offload.parsers is OffloadMode.INLINE
