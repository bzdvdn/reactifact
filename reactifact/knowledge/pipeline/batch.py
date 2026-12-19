"""Code-first knowledge pipeline: connector -> extract -> chunk -> embed -> index.

There is deliberately no YAML loader, CLI, plugin registry or type-string
factory. A pipeline is an ordinary object built from collaborators:

    pipeline = KnowledgePipeline(
        connector,
        chunker=SectionsChunker(max_tokens=400, overlap=60),
        embedder=ProviderEmbedder(resources.embedder),
        index=QdrantIndex(url, "knowledge"),
    )
    report = await pipeline.run(incremental=True, state_path="state.json")
    hits = await query(pipeline, "how do I install it?", top_k=5, hybrid=True)

The execution model is fixed and linear — this is ingestion, not agent
orchestration. `reactifact.knowledge.bridge` exposes the optional adapters
into `reactifact.Source` / `reactifact.Step`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ...logging import get_logger
from .._closers import aclose_of
from ..errors import ConfigError
from .reports import IngestFailure, IngestReport

logger = get_logger(__name__)

if TYPE_CHECKING:
    from . import KnowledgePipeline


@dataclass
class IngestJob:
    """One pipeline plus the `pipeline.run(**kwargs)` arguments for it."""

    pipeline: KnowledgePipeline
    run_kwargs: dict[str, Any] = field(default_factory=dict)


async def ingest_all(
    jobs: Sequence[KnowledgePipeline | IngestJob],
    *,
    max_concurrency: int = 1,
    close: bool = False,
) -> list[IngestReport]:
    """Run several pipelines, reporting a failed source instead of raising.

    Results keep the input order. A pipeline exception becomes a synthetic
    report with `status="failed"`, `error="Type: message"` and a `run`-stage
    `IngestFailure`. `max_concurrency=1` is the safe default: indexes and
    state files often expect one writer per source.

    With ``close=True`` each pipeline is closed in the same event loop after
    its run, including when it failed. Use it when this function owns the
    pipelines (a worker/script); leave it off when the caller reuses them.
    """
    if max_concurrency < 1:
        raise ConfigError("max_concurrency must be >= 1")
    normalized = [job if isinstance(job, IngestJob) else IngestJob(job) for job in jobs]
    semaphore = asyncio.Semaphore(max_concurrency)

    async def run_one(job: IngestJob) -> IngestReport:
        async with semaphore:
            started = time.monotonic()
            try:
                return await job.pipeline.run(**job.run_kwargs)
            except Exception as exc:  # noqa: BLE001 — batch reports failures
                message = f"{type(exc).__name__}: {exc}"
                return IngestReport(
                    documents_ingested=0,
                    chunks_indexed=0,
                    source_id=job.pipeline.source_id,
                    duration_ms=(time.monotonic() - started) * 1000.0,
                    documents_failed=1,
                    failures=[IngestFailure(uri="", stage="run", error=message)],
                    error=message,
                )
            finally:
                if close:
                    closer = aclose_of(job.pipeline)
                    if closer is not None:
                        try:
                            await closer()
                        except Exception:  # noqa: BLE001 — close must not mask a report
                            logger.warning(
                                "knowledge pipeline close failed for %s",
                                job.pipeline.source_id,
                                exc_info=True,
                            )

    return list(await asyncio.gather(*(run_one(job) for job in normalized)))


def ingest_all_sync(
    jobs: Sequence[KnowledgePipeline | IngestJob],
    *,
    max_concurrency: int = 1,
    close: bool = False,
) -> list[IngestReport]:
    """Synchronous `ingest_all` for schedulers/scripts."""
    return asyncio.run(ingest_all(jobs, max_concurrency=max_concurrency, close=close))
