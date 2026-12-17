"""Contract validation: catch a missing producer before running anything."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Flow, validate_contracts


class Question(BaseModel):
    text: str


class Middle(BaseModel):
    text: str


class Final(BaseModel):
    text: str


async def middle_producer(item: Question) -> Middle:
    return Middle(text=item.text)


PRODUCER_FLOW = Flow(name="validate-producer")
_producer_item = PRODUCER_FLOW.input(Question)
PRODUCER_FLOW.output(
    PRODUCER_FLOW.node(
        middle_producer,
        inputs={"item": _producer_item},
        name="producer",
        provenance=None,
    )
)


async def finish(item: Middle) -> Final:
    return Final(text=item.text)


FINISHER_FLOW = Flow(name="validate-finisher")
_finisher_item = FINISHER_FLOW.input(Middle)
FINISHER_FLOW.output(
    FINISHER_FLOW.node(
        finish,
        inputs={"item": _finisher_item},
        name="finisher",
        provenance=None,
    )
)


def run_validate_scene() -> dict[str, Any]:
    producer_groups = PRODUCER_FLOW.groups
    finisher_groups = FINISHER_FLOW.groups

    good = validate_contracts(
        groups=[*producer_groups, *finisher_groups],
        seeds=[Question],
        terminal=[Final],
    )
    bad = validate_contracts(
        groups=finisher_groups,
        seeds=[Question],
        terminal=[Final],
    )
    return {
        "ok": good.ok,
        "warnings": len(good.warnings),
        "bad_codes": [issue.code for issue in bad.errors],
        "bad_render": bad.render(),
    }
