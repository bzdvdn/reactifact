"""A tiny typed Flow + seed source for `reactifact daemon` tests."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Flow


class Tick(BaseModel):
    text: str


class Report(BaseModel):
    text: str


async def report(tick: Tick) -> Report:
    return Report(text=tick.text.upper())


def _build() -> Flow:
    flow = Flow("daemon")
    tick = flow.input(Tick)
    result = flow.node(report, inputs={"tick": tick}, name="report")
    flow.output(result)
    return flow


pipeline = _build()


def next_seed(sequence: int) -> Tick:
    return Tick(text=f"tick-{sequence}")
