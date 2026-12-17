"""A tiny Pipeline + seed source for `reactifact daemon` tests."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import Pipeline, step


class Tick(BaseModel):
    text: str


class Report(BaseModel):
    text: str


@step(select=Tick)
def report(tick: Tick) -> Report:
    return Report(text=tick.text.upper())


pipeline = Pipeline(seed_type=Tick, answer_type=Report)
pipeline.mount([report])


def next_seed(sequence: int) -> Tick:
    return Tick(text=f"tick-{sequence}")
