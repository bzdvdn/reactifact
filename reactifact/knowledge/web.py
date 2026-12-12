"""Optional FastAPI status router for knowledge ingestion.

Trace pages describe agent runs; ingestion is a background job with a
different lifecycle. This router is deliberately separate from
`reactifact.tracing.web` and reads the `DocStore` run history plus, when
configured, the `JobLedger`:

    from fastapi import FastAPI
    from reactifact.knowledge.web import create_knowledge_router

    app = FastAPI()
    app.include_router(
        create_knowledge_router(docstore, index=pipeline.index, ledger=ledger),
        prefix="/knowledge",
    )

It serves a small read-only page plus `GET /api/knowledge/status`,
`GET /api/knowledge/jobs` and `POST /api/knowledge/jobs/{id}/cancel`. FastAPI is
imported lazily, so the knowledge package stays importable without the `web`
extra.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .docstore import DocStore
from .indexes import CountableIndex, Indexer

if TYPE_CHECKING:
    from fastapi import APIRouter, Request

    from .ledger import JobLedger, JobRecord

_TEMPLATE = Path(__file__).parent / "templates" / "knowledge.html"


def _job_dict(job: JobRecord) -> dict[str, Any]:
    value = asdict(job)
    value["status"] = job.status.value
    return value


def create_knowledge_router(
    docstore: DocStore,
    *,
    index: Indexer | None = None,
    ledger: JobLedger | None = None,
    dependencies: Sequence[Any] = (),
) -> APIRouter:
    """Build the read-only status page and the job endpoints.

    `index` is optional: when given, the status page shows its backend type and
    point count for indexes implementing `CountableIndex`. `ledger` is optional:
    without it the page shows run history only and the job endpoints return an
    empty list.
    """
    from .._extras import require_extra

    require_extra("knowledge.web.create_knowledge_router", "fastapi", "web")

    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import HTMLResponse

    # `from __future__ import annotations` keeps handler hints as strings;
    # publish the lazily imported name so FastAPI can resolve `Request`.
    globals()["Request"] = Request

    router = APIRouter(dependencies=list(dependencies))

    async def _index_status() -> dict[str, Any]:
        if index is None:
            return {"type": None, "count": None}
        value = await index.count() if isinstance(index, CountableIndex) else None
        return {"type": type(index).__name__, "count": value}

    async def _status() -> dict[str, Any]:
        return {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "index": await _index_status(),
            "sources": docstore.snapshot(),
        }

    @router.get("/api/knowledge/status")
    async def knowledge_status() -> dict[str, Any]:
        return await _status()

    @router.get("/api/knowledge/jobs")
    async def knowledge_jobs(
        source: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if ledger is None:
            return []
        jobs = await ledger.list(source_id=source, status=status, limit=limit)
        return [_job_dict(job) for job in jobs]

    @router.get("/api/knowledge/jobs/{job_id}")
    async def knowledge_job(job_id: str) -> dict[str, Any]:
        if ledger is None:
            raise HTTPException(status_code=404, detail="job ledger is not configured")
        job = await ledger.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return _job_dict(job)

    @router.post("/api/knowledge/jobs/{job_id}/cancel")
    async def knowledge_job_cancel(job_id: str) -> dict[str, Any]:
        if ledger is None:
            raise HTTPException(status_code=404, detail="job ledger is not configured")
        job = await ledger.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        await ledger.cancel(job_id)
        return {"ok": True, "id": job_id}

    @router.get("", response_class=HTMLResponse)
    @router.get("/", response_class=HTMLResponse)
    async def knowledge_page(request: Request) -> str:
        base = (request.scope.get("root_path", "") + request.url.path).rstrip("/")
        text = _TEMPLATE.read_text(encoding="utf-8")
        return text.replace("__BASE__", base)

    return router


__all__ = ["create_knowledge_router"]
