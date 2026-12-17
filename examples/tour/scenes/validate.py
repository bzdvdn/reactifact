"""Contract validation: catch a missing producer before running anything."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import validate_contracts
from reactifact.flow.legacy import Flow


class Question(BaseModel):
    text: str


class Middle(BaseModel):
    text: str


class Final(BaseModel):
    text: str


PRODUCER_FLOW = Flow(name="validate-producer")


@PRODUCER_FLOW.node(provenance=None, name="producer")
async def middle_producer(item: Question) -> Middle:
    return Middle(text=item.text)


PRODUCER_FLOW.start(middle_producer).finish(middle_producer)

FINISHER_FLOW = Flow(name="validate-finisher")


@FINISHER_FLOW.node(provenance=None, name="finisher")
async def finish(item: Middle) -> Final:
    return Final(text=item.text)


FINISHER_FLOW.start(finish).finish(finish)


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
