"""Microbenchmark: framework/runtime overhead on the deterministic path.

    .venv/bin/python -m examples.support.bench

This measures the support pipeline with the knowledge query and policy
arithmetic, but no LLM. It is intentionally not an LLM benchmark: model latency
dominates real turns. Use it to see the runtime/trace overhead per run.
"""

from __future__ import annotations

import statistics
import tempfile
import time
from pathlib import Path

from reactifact.tracing import TraceStore

from examples.support.models import Question
from examples.support.pipeline import build_app

N = 200
QUESTION = Question(text="refund ORD-1042", order_id="ORD-1042")


def measure(label: str, *, traced: bool) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = TraceStore(str(Path(tmp) / "traces.db")) if traced else None
        app = build_app(trace_store=store)
        for _ in range(5):  # warm up the lazy policy index and imports
            app.run(QUESTION)
        samples: list[float] = []
        for _ in range(N):
            started = time.perf_counter()
            app.run(QUESTION)
            samples.append((time.perf_counter() - started) * 1000.0)
    samples.sort()
    p50 = statistics.median(samples)
    p95 = samples[int(len(samples) * 0.95) - 1]
    print(
        f"{label:<10} {p50:8.2f} ms median  {p95:8.2f} ms p95  {1000 / p50:7.1f} runs/s"
    )


def main() -> None:
    print(f"Northstar Support benchmark — {N} runs, no model calls")
    measure("no trace", traced=False)
    measure("traced", traced=True)


if __name__ == "__main__":
    main()
