"""`Step` output declaration: `produces`, return annotation or `Step(Model)`."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from reactifact._step import Step


class Primary(BaseModel):
    text: str


class Extra(BaseModel):
    text: str


def test_step_is_no_longer_generic():
    with pytest.raises(TypeError, match="not subscriptable"):

        class OldStyle(Step[Primary]):  # type: ignore[type-arg]
            pass


def test_step_produces_and_extra_creates():
    class Valid(Step):
        produces = (Primary, Extra)

        async def run(self, item: Primary) -> Primary:
            return item

    step = Valid()
    assert step.produces == (Primary, Extra)
    assert step.artifact_type is Primary


def test_step_constructor_keeps_the_artifact_type():
    step = Step(Primary)
    assert step.produces == (Primary,)
    assert step.artifact_type is Primary


def test_step_target_only_constructor_keeps_the_tracked_type():
    step = Step(Primary, produces=())
    assert step.produces == ()
    assert step.artifact_type is Primary
