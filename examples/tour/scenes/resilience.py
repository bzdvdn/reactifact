"""Retries and deadlines: an agent that fails once, and a step that hangs."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Context, Flow, RetryPolicy


class Job(BaseModel):
    text: str


class Done(BaseModel):
    text: str


def _build_flaky_flow() -> tuple[Flow, dict[str, int]]:
    calls = {"count": 0}

    async def flaky(job: Job) -> Artifact[Done]:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("transient upstream failure")
        return Artifact(Done(text=job.text.upper()), id="done:retry")

    flow = Flow(name="flaky")
    job = flow.input(Job)
    flow.output(
        flow.node(
            flaky,
            inputs={"job": job},
            name="flaky",
            provenance=None,
            retry=RetryPolicy(max_attempts=2, backoff=0),
        )
    )
    return flow, calls


def _build_slow_flow() -> Flow:
    async def slow(job: Job) -> Artifact[Done]:
        await asyncio.sleep(0.2)
        return Artifact(Done(text=job.text), id="done:slow")

    flow = Flow(name="slow")
    job = flow.input(Job)
    flow.output(
        flow.node(
            slow,
            inputs={"job": job},
            name="slow",
            provenance=None,
            timeout=0.01,
        )
    )
    return flow


async def run_resilience() -> dict[str, Any]:
    flaky_flow, calls = _build_flaky_flow()
    context = Context()
    context.create(Job(text="retry me"), id="job:retry")
    app = flaky_flow.compile(validate=False)
    started = time.monotonic()
    await app.runtime(context).arun()
    retry_ms = (time.monotonic() - started) * 1000

    slow_context = Context()
    slow_context.create(Job(text="too slow"), id="job:slow")
    timed_out = False
    try:
        slow_app = _build_slow_flow().compile(validate=False)
        await slow_app.runtime(slow_context).arun()
    except TimeoutError:
        timed_out = True

    done = context.latest(Done)
    return {
        "attempts": calls["count"],
        "answer": done.data.text if done is not None else None,
        "retry_ms": round(retry_ms, 1),
        "timed_out": timed_out,
        "artifacts_after_timeout": len(slow_context.list_artifacts(Done)),
    }
