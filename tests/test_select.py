"""`Select`: annotation-driven input selection for steps."""

from __future__ import annotations

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import (
    Agent,
    ArtifactKey,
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
        agents=[Agent(steps=[pick], consumes=[Consume(Doc)], name="pick")],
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
        agents=[Agent(steps=[answer], consumes=[Consume(Trigger)], name="answer")],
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
        pipeline.agent(answer)


def test_data_only_input_is_still_validated_as_required():
    from reactifact import validate_contracts

    @step
    def make(
        trigger: Trigger,
        doc: Annotated[Doc, Select.data_only()],
    ) -> Answer:
        return Answer(text=doc.text)

    binding = Agent(
        steps=[make],
        consumes=[Consume(Trigger)],
        name="make",
    )

    ok = validate_contracts(agents=[binding], seeds=[Trigger, Doc], terminal=[Answer])
    assert ok.ok

    missing = validate_contracts(agents=[binding], seeds=[Trigger], terminal=[Answer])
    assert any(issue.code == "unknown_input" for issue in missing.issues)


def test_when_is_callable_from_the_class_and_from_an_instance():
    from typing import get_type_hints

    predicate = lambda doc: doc.text == "ok"  # noqa: E731

    def annotated(doc: Annotated[Doc, Select.when(predicate)]) -> None: ...

    hints = get_type_hints(
        annotated,
        localns={"predicate": predicate, "Select": Select, "Doc": Doc},
        include_extras=True,
    )
    metadata = hints["doc"].__metadata__
    assert isinstance(metadata[0], Select)
    assert metadata[0].condition is not None

    instance = Select.by_field("text", "ok").when(predicate)
    assert instance is not None
    assert instance.artifact_type is None
    assert instance.condition is not None


def test_select_describe_reports_gate_and_read_only():
    data_only = Select.data_only().describe()
    assert data_only.gate is False
    assert data_only.read_only is True
    assert data_only.kind == "read_only"

    plain = Select().describe()
    assert plain.gate is True
    assert plain.read_only is False
    assert plain.kind == "read"


def _run_mode_step(step_obj, seed):
    context = Context()
    context.create(seed(kind="x", text="hello"), id="seed")
    asyncio.run(Runtime(context, steps=[step_obj]).arun())
    return context


def test_select_all_needs_a_list_annotation():
    @step
    def bad(seed: Annotated[Doc, Select.all()]) -> Answer:
        return Answer(text=seed.text)

    with pytest.raises(TypeError, match=r"Select\.all\(\) requires a list"):
        _run_mode_step(bad, Doc)


def test_select_latest_needs_a_scalar_annotation():
    @step
    def bad(seeds: Annotated[list[Doc], Select.latest()]) -> Answer:
        return Answer(text=seeds[-1].text)

    with pytest.raises(TypeError, match=r"Select\.latest\(\) requires a single"):
        _run_mode_step(bad, Doc)


def test_select_all_reads_every_match_on_a_list_annotation():
    @step
    def take(seeds: Annotated[list[Doc], Select.all()]) -> Answer:
        return Answer(text="|".join(seed.text for seed in seeds))

    context = _run_mode_step(take, Doc)
    assert context.latest(Answer).data.text == "hello"


def test_two_parameters_of_the_same_type_resolve_by_their_own_select():
    @step
    def take(
        policy: Annotated[Doc, Select.by_field("kind", "policy")],
        faq: Annotated[Doc, Select.by_field("kind", "faq")],
    ) -> Answer:
        return Answer(text=f"{policy.text}|{faq.text}")

    context = Context()
    context.create(Doc(kind="policy", text="policy-doc"))
    context.create(Doc(kind="faq", text="faq-doc"))
    asyncio.run(Runtime(context, steps=[take]).arun())

    assert context.latest(Answer).data.text == "policy-doc|faq-doc"


def test_data_only_with_a_condition_still_filters_the_parameter():
    @step
    def take(
        trigger: Trigger,
        policy: Annotated[Doc, Select.by_field("kind", "policy").read_only()],
    ) -> Answer:
        return Answer(text=f"{trigger.text}:{policy.text}")

    context = Context()
    context.create(Doc(kind="draft", text="draft-doc"))
    context.create(Doc(kind="policy", text="policy-doc"))
    context.create(Trigger(text="go"))
    asyncio.run(Runtime(context, steps=[take]).arun())

    assert context.latest(Answer).data.text == "go:policy-doc"


def test_unscoped_survives_the_consume_round_trip():
    select = Select.data_only().unscoped()
    consume = select.to_consume(Doc)

    assert consume.cross_turn is True
    assert consume.wakes is False

    round_trip = Select.from_consume(consume)
    assert round_trip.cross_turn is True
    assert round_trip.describe().unscoped is True
    assert round_trip.describe().read_only is True
