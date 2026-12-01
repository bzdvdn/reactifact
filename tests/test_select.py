"""`Select`: annotation-driven input selection for steps."""

from __future__ import annotations

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import (
    ArtifactKey,
    Binding,
    Consume,
    Context,
    Event,
    Pipeline,
    Select,
    step,
)
from reactifact.runtime import Runtime


class Doc(BaseModel):
    kind: str
    text: str


class Trigger(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def test_select_by_field_filters_the_parameter():
    @step(produces=Answer)
    async def pick(
        doc: Annotated[Doc, Select.by_field("kind", "policy")],
    ) -> Answer:
        return Answer(text=doc.text)

    ctx = Context()
    ctx.create(Doc(kind="draft", text="draft"))
    ctx.create(Doc(kind="policy", text="policy"))
    runtime = Runtime(
        ctx,
        bindings=[Binding(steps=[pick], consumes=[Consume(Doc)], name="pick")],
    )
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "policy"


def test_select_data_only_collects_without_gating():
    @step(produces=Answer)
    async def answer(
        trigger: Trigger,
        doc: Annotated[Doc, Select.data_only()],
    ) -> Answer:
        return Answer(text=f"{trigger.text}:{doc.text}")

    ctx = Context()
    ctx.create(Doc(kind="draft", text="doc"))
    ctx.create(Trigger(text="go"))
    runtime = Runtime(
        ctx,
        bindings=[Binding(steps=[answer], consumes=[Consume(Trigger)], name="answer")],
    )
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "go:doc"


def test_select_after_delete_is_a_delete_gate():
    @step(produces=Answer)
    async def gone(
        event: Annotated[Event, Select.after_delete(Doc)],
    ) -> Answer:
        return Answer(text=str(event.type))

    assert [spec.artifact_type for spec in gone.gate_specs() or ()] == [Doc]
    assert gone.selects[0].deleted_type is Doc


def test_select_idempotent_uses_an_artifact_key():
    from reactifact.consume import IdempotentConsume

    key = ArtifactKey(Answer, prefix="answer", field="text")
    consume = Select.idempotent(key).to_consume()

    assert isinstance(consume, IdempotentConsume)
    assert consume.artifact_type is Answer


def test_pipeline_bind_requires_consumes():
    @step(produces=Answer)
    async def answer(trigger: Trigger) -> Answer:
        return Answer(text=trigger.text)

    pipeline = Pipeline(seed_type=Trigger, answer_type=Answer)
    with pytest.raises(TypeError, match="consumes"):
        pipeline.bind(answer)


def test_data_only_input_is_still_validated_as_required():
    from reactifact import validate_contracts

    @step
    def make(
        trigger: Trigger,
        doc: Annotated[Doc, Select.data_only()],
    ) -> Answer:
        return Answer(text=doc.text)

    binding = Binding(
        steps=[make],
        consumes=[Consume(Trigger)],
        name="make",
    )

    ok = validate_contracts(bindings=[binding], seeds=[Trigger, Doc], terminal=[Answer])
    assert ok.ok

    missing = validate_contracts(bindings=[binding], seeds=[Trigger], terminal=[Answer])
    assert any(issue.code == "unknown_input" for issue in missing.issues)
