"""FastAPI shell: the framework's /knowledge jobs page plus a query endpoint.

    python -m examples.knowledge_formats.web
    open http://127.0.0.1:8000/knowledge/

`/knowledge/` is `reactifact.knowledge.web.create_knowledge_router`: it reads
the same `JsonDocStore` run history and `SqliteJobLedger` the CLI writes, so a
`reactifact knowledge sync` from cron shows up on the page. `/api/query` is the
demo's own retrieval endpoint; it uses the persisted `SqliteIndex`.
"""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from reactifact.knowledge import JsonDocStore, SqliteIndex, SqliteJobLedger
from reactifact.knowledge.web import create_knowledge_router

from .pipeline import (
    build_pipeline,
    index_path,
    jobs_path,
    run_ingest,
    state_path,
)


def create_app(*, ingest: bool = True) -> FastAPI:
    """Build the app. `ingest=False` serves an existing index without a run."""
    if ingest:
        run_ingest()

    store = JsonDocStore(state_path())
    index = SqliteIndex(str(index_path()))
    pipeline = build_pipeline(index=index)
    ledger = SqliteJobLedger(jobs_path())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await pipeline.aclose()

    app = FastAPI(
        title="knowledge formats — reactifact",
        description="Mixed-format ingest, job ledger and retrieval demo.",
        lifespan=lifespan,
    )
    app.include_router(
        create_knowledge_router(store, index=index, ledger=ledger),
        prefix="/knowledge",
    )

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/knowledge/")

    @app.get("/api/query")
    async def query(q: str, top_k: int = 3, hybrid: bool = True) -> dict[str, Any]:
        hits = await pipeline.query(
            q,
            top_k=min(max(1, top_k), 20),
            hybrid=hybrid,
        )
        return {
            "query": q,
            "hits": [
                {
                    "uri": hit.source_uri,
                    "score": round(hit.score, 4),
                    "text": hit.text,
                }
                for hit in hits
            ],
        }

    return app


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-ingest", action="store_true")
    args = parser.parse_args(argv)

    app = create_app(ingest=not args.no_ingest)
    print(f"http://{args.host}:{args.port}/knowledge/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
