"""One daemon tick: fresh Context, one agent, one committed report."""

from __future__ import annotations

from datetime import UTC, datetime

from reactifact import Application, Budget, Flow, RunConfig

from app.config import Settings
from app.models import Report, Tick
from app.monitor import monitor
from app.resources import build_resources


def build_budget(settings: Settings) -> Budget:
    return Budget(
        max_runs=settings.budget_max_runs,
        max_iterations=settings.budget_max_iterations,
        max_seconds=settings.budget_max_seconds,
        max_tool_calls=settings.budget_max_tool_calls,
        max_tokens=settings.budget_max_tokens,
        max_cost=settings.budget_max_cost,
    )


def build_flow(*, timeout: float | None = None) -> Flow:
    flow = Flow(name="daemon-monitor")
    tick = flow.input(Tick)
    monitor_node = flow.node(
        monitor,
        inputs={"tick": tick},
        name="monitor",
        timeout=timeout,
    )
    flow.output(monitor_node)
    return flow


#: The settings-independent definition; CLI `contracts`/`validate` can load it.
flow = build_flow()


def build_run_config(settings: Settings) -> RunConfig:
    return RunConfig(
        resources=lambda ctx: build_resources(settings),
        budget=build_budget(settings),
        traces=settings.trace_path if settings.tracing_enabled else None,
    )


def build_app(settings: Settings) -> Application:
    """One runnable app: the pipeline, budget, resources and trace store."""
    return build_flow(timeout=settings.agent_timeout_seconds).compile(
        config=build_run_config(settings)
    )


def next_tick(sequence: int) -> Tick:
    return Tick(sequence=sequence, at=datetime.now(UTC))


async def run_once(settings: Settings, sequence: int) -> Report | None:
    async with build_app(settings) as app:
        result = await app.arun(next_tick(sequence))
    report = result.latest(Report)
    return report.data if report is not None else None


__all__ = [
    "build_app",
    "build_budget",
    "build_flow",
    "build_run_config",
    "next_tick",
    "flow",
    "run_once",
]
