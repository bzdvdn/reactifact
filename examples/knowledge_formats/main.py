"""Run the mixed-format ingest, inspect extraction, or serve the jobs page.

The demo is the framework CLI's code path without flags: a registry, an
`IngestSpec`, a SQLite job ledger and `run_specs_sync`. It then queries the
persisted SQLite index so the same corpus proves extraction, chunking,
embedding and retrieval in one run.

    python -m examples.knowledge_formats
    python -m examples.knowledge_formats extract
    python -m examples.knowledge_formats jobs
    python -m examples.knowledge_formats serve --port 8000

The framework CLI form (cron/Kubernetes/Celery all use the same primitives):

    reactifact knowledge sync examples.knowledge_formats.pipeline:REGISTRY \\
        --source corpus --state .reactifact/knowledge_formats/state.json \\
        --jobs-db .reactifact/knowledge_formats/jobs.sqlite3
    reactifact knowledge jobs --jobs-db .reactifact/knowledge_formats/jobs.sqlite3
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import os
import sys

from reactifact.knowledge import (
    AutoExtractor,
    IngestReport,
    IngestStatus,
    SqliteJobLedger,
)

from .corpus import ensure_corpus
from .pipeline import (
    build_connector,
    build_pipeline,
    corpus_dir,
    jobs_path,
    run_ingest,
)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dir",
        help="state/index/jobs directory (default .reactifact/knowledge_formats)",
    )
    parser.add_argument("--root", help="corpus directory")
    parser.add_argument(
        "--store",
        choices=("filesystem", "gcs", "azure"),
        help="source backend (default filesystem)",
    )


def _apply_common(args: argparse.Namespace) -> None:
    if args.dir:
        os.environ["KNOWLEDGE_FORMATS_DIR"] = args.dir
    if args.root:
        os.environ["KNOWLEDGE_FORMATS_ROOT"] = args.root
    if args.store:
        os.environ["KNOWLEDGE_FORMATS_STORE"] = args.store


def _print_report(report: IngestReport) -> None:
    line = (
        f"{report.source_id:<10} {report.status.value:<8}"
        f" docs={report.documents_ingested} chunks={report.chunks_indexed}"
        f" changed={report.documents_changed} skipped={report.documents_skipped}"
        f" deleted={report.documents_deleted}"
    )
    if report.skipped:
        line += f" ({report.reason})"
    if report.error:
        line += f" error={report.error}"
    print(line)
    for failure in report.failures:
        print(f"  failed {failure.uri} [{failure.stage}]: {failure.error}")


def _print_jobs(limit: int = 10) -> None:
    jobs = asyncio.run(SqliteJobLedger(jobs_path()).list(limit=limit))
    if not jobs:
        print("no jobs yet")
        return
    print(
        f"{'ID':<10} {'SOURCE':<10} {'STATUS':<9} {'STARTED':<20}"
        f" {'DOCS':>5} {'CHUNKS':>7}"
    )
    for job in jobs:
        stats = job.stats or {}
        print(
            f"{job.id[:8]:<10} {job.source_id:<10} {job.status.value:<9}"
            f" {(job.started_at or ''):<20}"
            f" {int(stats.get('documents_ingested', 0)):>5}"
            f" {int(stats.get('chunks_indexed', 0)):>7}"
        )


async def _query(text: str, top_k: int) -> None:
    pipeline = build_pipeline()
    try:
        hits = await pipeline.query(text, top_k=top_k, hybrid=True)
    finally:
        await pipeline.aclose()

    print(f"\nquery: {text!r} (hybrid, top {top_k})")
    if not hits:
        print("  no hits")
        return
    for rank, hit in enumerate(hits, start=1):
        preview = " ".join(hit.text.split())[:100]
        print(f"  [{rank}] {hit.source_uri:<14} score={hit.score:.3f}  {preview}")


async def _extract() -> int:
    connector = build_connector()
    extractor = AutoExtractor()
    try:
        documents = await connector.fetch()
        for raw in documents:
            extracted = await extractor.extract(raw)
            print(f"{raw.uri:<14} title={extracted.title!r}")
            for section in extracted.sections:
                heading = section.heading or "(body)"
                body = " ".join(section.body.split())[:88]
                print(f"  - {heading}: {body}")
    finally:
        closer = getattr(connector, "aclose", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    root = ensure_corpus(corpus_dir())
    files = sorted(path for path in root.iterdir() if path.is_file())
    print(f"corpus   {root} ({len(files)} files)")
    for path in files:
        print(f"  {path.name:<14} {path.stat().st_size:>6} B")

    print("\ningest (run_specs_sync + SqliteJobLedger)")
    reports = run_ingest()
    for report in reports:
        _print_report(report)

    print("\nledger")
    _print_jobs()

    asyncio.run(_query(args.query, args.top_k))
    print(
        "\nnext: python -m examples.knowledge_formats serve"
        "   # /knowledge jobs page + /api/query"
    )
    return 0 if all(report.status is IngestStatus.OK for report in reports) else 1


def cmd_extract(args: argparse.Namespace) -> int:
    del args
    return asyncio.run(_extract())


def cmd_jobs(args: argparse.Namespace) -> int:
    _print_jobs(args.limit)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .web import create_app

    app = create_app(ingest=not args.no_ingest)
    print(f"http://{args.host}:{args.port}/knowledge/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")

    demo = sub.add_parser("demo", help="ingest, show the ledger, query the index")
    _add_common(demo)
    demo.add_argument("--query", default="manager approval above $100")
    demo.add_argument("--top-k", type=int, default=3)
    demo.set_defaults(func=cmd_demo)

    extract = sub.add_parser("extract", help="print the extracted CCT sections")
    _add_common(extract)
    extract.set_defaults(func=cmd_extract)

    jobs = sub.add_parser("jobs", help="list ledger jobs")
    _add_common(jobs)
    jobs.add_argument("--limit", type=int, default=10)
    jobs.set_defaults(func=cmd_jobs)

    serve = sub.add_parser("serve", help="serve /knowledge and /api/query")
    _add_common(serve)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--no-ingest",
        action="store_true",
        help="serve the existing index instead of running a job first",
    )
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(argv) if argv is not None else sys.argv[1:]
    if not raw or raw[0].startswith("-"):
        raw = ["demo", *raw]

    args = build_parser().parse_args(raw)
    _apply_common(args)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
