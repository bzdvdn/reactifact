"""Contract validation: catch a missing producer before running anything."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Binding, Consume, Step, validate_contracts


class Question(BaseModel):
    text: str


class Middle(BaseModel):
    text: str


class Final(BaseModel):
    text: str


class MiddleProducer(Step):
    produces = (Middle,)

    async def run(self, item: Question) -> Middle:
        return Middle(text=item.text)


class Finish(Step):
    produces = (Final,)

    async def run(self, item: Middle) -> Final:
        return Final(text=item.text)


def run_validate_scene() -> dict[str, Any]:
    producer = Binding(
        steps=[MiddleProducer()], consumes=[Consume(Question)], name="producer"
    )
    finisher = Binding(steps=[Finish()], consumes=[Consume(Middle)], name="finisher")

    good = validate_contracts(
        bindings=[producer, finisher],
        seeds=[Question],
        terminal=[Final],
    )
    bad = validate_contracts(
        bindings=[finisher],
        seeds=[Question],
        terminal=[Final],
    )
    return {
        "ok": good.ok,
        "warnings": len(good.warnings),
        "bad_codes": [issue.code for issue in bad.errors],
        "bad_render": bad.render(),
    }
