"""`Select`: annotation-driven input selection for steps."""

from __future__ import annotations

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import ArtifactKey, Consume, Context, Event
from reactifact._group import Group
from reactifact._pipeline import Pipeline
from reactifact._step import Select, Step, TypedSelect, step
from reactifact.runtime import Runtime


class Doc(BaseModel):
    kind: str
    text: str


DOC_KEY = ArtifactKey(Doc, prefix="doc", field="kind")


class Trigger(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def test_typed_select_is_public():
    bound = Select[Doc]
    assert type(bound) is TypedSelect
    assert bound.artifact_type is Doc
    assert isinstance(bound.by_field("kind", "policy"), Select)


def test_select_debounce_read_only_and_absent():
    debounced = Select[Doc].by_status("ready").debounce().to_consume()
    assert debounced.artifact_type is Doc
    assert debounced.debounce is True

    read_only = Select[Doc].read_only().to_consume()
    assert read_only.wakes is False

    absent = Select[Doc].absent(Doc, key=lambda data: data.kind).to_consume()
    assert absent.require == (Doc,)
    assert absent.forbid == (Doc,)


def test_select_subclasses_alias():
    consume = Select[Doc].subclasses().to_consume()
    assert consume.include_subclasses is True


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
        groups=[Group(steps=[pick], on=[Consume(Doc)], name="pick")],
    )
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "policy"


def test_select_by_id_filters_the_parameter():
    @step(produces=Answer)
    async def pick(doc: Annotated[Doc, Select.by_id("doc:2")]) -> Answer:
        return Answer(text=doc.text)

    ctx = Context()
    ctx.create(Doc(kind="draft", text="first"), id="doc:1")
    ctx.create(Doc(kind="policy", text="second"), id="doc:2")
    runtime = Runtime(
        ctx,
        groups=[Group(steps=[pick], on=[Consume(Doc)], name="pick")],
    )
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "second"


def test_select_by_key_derives_the_artifact_id():
    @step(produces=Answer)
    async def pick(
        doc: Annotated[Doc, Select[Doc].by_key(DOC_KEY, "policy")],
    ) -> Answer:
        return Answer(text=doc.text)

    ctx = Context()
    ctx.create(Doc(kind="draft", text="draft"), id="doc:draft")
    ctx.create(Doc(kind="policy", text="policy"), id="doc:policy")
    runtime = Runtime(
        ctx,
        groups=[Group(steps=[pick], on=[Consume(Doc)], name="pick")],
    )
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "policy"


def test_select_by_id_and_by_key_describe_the_contract():
    key = ArtifactKey(Answer, prefix="answer", field="query_id")

    by_id = Select[Answer].by_id("answer:42")
    assert by_id.artifact_type is Answer
    assert by_id.describe().condition == "id == 'answer:42'"

    by_key = Select[Answer].by_key(key, "42")
    assert by_key.artifact_type is Answer
    assert by_key.describe().condition == "id == 'answer:42'"

    with pytest.raises(TypeError, match="by_id"):
        Select.by_id("")
    with pytest.raises(TypeError, match="by_key"):
        Select.by_key("not-a-key")


def test_step_on_collects_reads_without_gating():
    @step(produces=Answer)
    async def answer(trigger: Trigger, doc: Doc) -> Answer:
        return Answer(text=f"{trigger.text}:{doc.text}")

    ctx = Context()
    ctx.create(Doc(kind="draft", text="doc"))
    ctx.create(Trigger(text="go"))
    runtime = Runtime(
        ctx,
        groups=[Group(steps=[answer], on=[Consume(Trigger)], name="answer")],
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


def test_pipeline_mount_infers_the_single_trigger():
    @step(produces=Answer)
    async def answer(trigger: Trigger) -> Answer:
        return Answer(text=trigger.text)

    pipeline = Pipeline(seed_type=Trigger, answer_type=Answer)
    group = pipeline.mount(answer)[0]

    assert group.consumes[0].artifact_type is Trigger


def test_pipeline_mount_keeps_multi_input_steps_for_low_level_runtime():
    @step(produces=Answer)
    async def answer(trigger: Trigger, doc: Doc) -> Answer:
        return Answer(text=f"{trigger.text}:{doc.text}")

    pipeline = Pipeline(seed_type=Trigger, answer_type=Answer)
    group = pipeline.mount(answer)[0]

    assert group.name == "answer"


def test_read_input_is_still_validated_as_required():
    from reactifact import validate_contracts

    @step()
    def make(trigger: Trigger, doc: Doc) -> Answer:
        return Answer(text=doc.text)

    agent = Group(steps=[make], on=[Consume(Trigger)], name="make")

    ok = validate_contracts(groups=[agent], seeds=[Trigger, Doc], terminal=[Answer])
    assert ok.ok

    missing = validate_contracts(groups=[agent], seeds=[Trigger], terminal=[Answer])
    assert any(issue.code == "unknown_input" for issue in missing.issues)


def test_when_is_a_constructor_only():
    from typing import get_type_hints

    predicate = lambda a: a.data.text == "ok"  # noqa: E731

    def annotated(doc: Annotated[Doc, Select.when(predicate)]) -> None: ...

    hints = get_type_hints(
        annotated,
        localns={"predicate": predicate, "Select": Select, "Doc": Doc},
        include_extras=True,
    )
    metadata = hints["doc"].__metadata__
    assert isinstance(metadata[0], Select)
    assert metadata[0].condition is not None

    typed = Select[Doc].when(predicate)
    assert typed.artifact_type is Doc
    assert typed.condition is not None

    with pytest.raises(AttributeError, match="constructor"):
        Select.by_field("text", "ok").when(predicate)


def test_select_describe_reports_gate_and_read_only():
    read_only = Select.from_consume(Consume(Doc, wakes=False)).describe()
    assert read_only.gate is False
    assert read_only.read_only is True
    assert read_only.kind == "read_only"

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


def test_on_read_with_a_condition_still_filters_the_parameter():
    @step()
    def take(
        trigger: Trigger,
        policy: Annotated[Doc, Select.by_field("kind", "policy")],
    ) -> Answer:
        return Answer(text=f"{trigger.text}:{policy.text}")

    context = Context()
    context.create(Doc(kind="draft", text="draft-doc"))
    context.create(Doc(kind="policy", text="policy-doc"))
    context.create(Trigger(text="go"))
    asyncio.run(Runtime(context, steps=[take]).arun())

    assert context.latest(Answer).data.text == "go:policy-doc"


def test_unscoped_survives_the_consume_round_trip():
    select = Select.from_consume(Consume(Doc, wakes=False)).unscoped()
    consume = select.to_consume(Doc)

    assert consume.cross_turn is True
    assert consume.wakes is False

    round_trip = Select.from_consume(consume)
    assert round_trip.cross_turn is True
    assert round_trip.describe().unscoped is True
    assert round_trip.describe().read_only is True


class Marker(BaseModel):
    text: str


class PolicyOut(BaseModel):
    text: str


class FaqOut(BaseModel):
    text: str


class PolicyStep(Step):
    produces = (PolicyOut,)

    async def run(self, doc: Doc, marker: Marker | None) -> PolicyOut:
        return PolicyOut(text=f"policy:{doc.text}:{marker.text if marker else ''}")


class FaqStep(Step):
    produces = (FaqOut,)

    async def run(self, doc: Doc, marker: Marker | None) -> FaqOut:
        return FaqOut(text=f"faq:{doc.text}:{marker.text if marker else ''}")


def test_on_filters_steps_inside_separate_groups():
    policy = Group(
        steps=[PolicyStep()],
        on=Select[Doc].by_field("kind", "policy"),
        name="policy",
    )
    faq = Group(
        steps=[FaqStep()],
        on=Select[Doc].by_field("kind", "faq"),
        name="faq",
    )
    context = Context()
    context.create(Doc(kind="policy", text="p"), id="policy")
    context.create(Doc(kind="faq", text="f"), id="faq")
    context.create(Marker(text="m"), id="marker")

    asyncio.run(Runtime(context, groups=[policy, faq]).arun())

    assert [a.data.text for a in context.list_artifacts(PolicyOut)] == ["policy:p:m"]
    assert [a.data.text for a in context.list_artifacts(FaqOut)] == ["faq:f:m"]


def test_on_drives_low_level_runtime_triggers():
    context = Context()
    context.create(Doc(kind="faq", text="f"), id="faq")
    group = Group(
        steps=[PolicyStep()],
        on=Select[Doc].by_field("kind", "policy"),
        name="policy",
    )

    asyncio.run(Runtime(context, groups=[group]).arun())

    assert context.list_artifacts(PolicyOut) == []


def test_on_requires_an_explicit_type():
    class TypelessOn(Step):
        produces = (PolicyOut,)

        async def run(self, doc: Doc) -> PolicyOut:
            return PolicyOut(text=doc.text)

    with pytest.raises(TypeError, match="explicit artifact type"):
        Group(steps=[TypelessOn()], on=Select.by_field("kind", "policy"))


def test_typed_select_builder_binds_the_artifact_type():
    assert Select[Doc].by_field("kind", "policy").artifact_type is Doc
    assert Select[Doc].by_status("ready").artifact_type is Doc
    assert Select[Doc].latest().artifact_type is Doc
    assert Select[Doc].all().artifact_type is Doc
    assert Select[Doc].on_create().artifact_type is Doc
    assert Select[Doc].when(lambda a: True).artifact_type is Doc
    assert Select[Doc].latest().unscoped().cross_turn is True
    assert repr(Select[Doc]) == "Select[Doc]"


class Question(BaseModel):
    kind: str
    text: str


class PinnedNote(BaseModel):
    kind: str
    text: str


class CombinedOut(BaseModel):
    text: str


class CombinedStep(Step):
    produces = (CombinedOut,)

    async def run(
        self,
        question: Question | None,
        note: PinnedNote | None,
    ) -> CombinedOut:
        asked = question.text if question is not None else "-"
        pinned = note.text if note is not None else "-"
        return CombinedOut(text=f"{asked}:{pinned}")


def test_on_combines_filters_for_different_types():
    group = Group(
        steps=[CombinedStep()],
        on=(
            Select[Question].by_field("kind", "user"),
            Select[PinnedNote].by_field("kind", "pinned"),
        ),
        name="combined",
    )
    question_context = Context()
    question_context.create(Question(kind="user", text="q"))
    asyncio.run(Runtime(question_context, groups=[group]).arun())
    assert [a.data.text for a in question_context.list_artifacts(CombinedOut)] == [
        "q:-"
    ]

    note_context = Context()
    note_context.create(PinnedNote(kind="pinned", text="n"))
    asyncio.run(Runtime(note_context, groups=[group]).arun())
    assert [a.data.text for a in note_context.list_artifacts(CombinedOut)] == ["-:n"]


def test_on_combines_conditions_for_the_same_type():
    class EitherKindStep(Step):
        produces = (CombinedOut,)

        async def run(self, doc: Doc) -> CombinedOut:
            return CombinedOut(text=doc.text)

    group = Group(
        steps=[EitherKindStep()],
        on=(
            Select[Doc].by_field("kind", "policy"),
            Select[Doc].by_field("kind", "faq"),
        ),
        name="either",
    )
    faq_context = Context()
    faq_context.create(Doc(kind="faq", text="f"))
    asyncio.run(Runtime(faq_context, groups=[group]).arun())
    assert [a.data.text for a in faq_context.list_artifacts(CombinedOut)] == ["f"]

    draft_context = Context()
    draft_context.create(Doc(kind="draft", text="d"))
    asyncio.run(Runtime(draft_context, groups=[group]).arun())
    assert draft_context.list_artifacts(CombinedOut) == []


def test_select_type_constructor_is_rejected():
    with pytest.raises(TypeError, match=r"Select\[Type\]"):
        Select(Doc)


def test_when_receives_the_artifact_wrapper():
    read = Select[Doc].when(lambda artifact: artifact.data.kind == "policy")
    context = Context()
    context.create(Doc(kind="policy", text="p"))
    context.create(Doc(kind="draft", text="d"))

    assert [artifact.data.text for artifact in read.collect(context)] == ["p"]


def test_select_by_fields_builds_a_compound_condition():
    select = Select.by_fields(
        {"kind": "policy", "text": ("!=", "draft")},
    )

    assert select.describe().condition == "(kind == 'policy') and (text != 'draft')"
    assert Select[Doc].by_fields({"kind": "policy"}).artifact_type is Doc


def test_select_by_fields_supports_operators_and_type_first_form():
    assert Select.by_fields(
        Doc, {"kind": ("in", ["policy", "faq"])}
    ).describe().condition == ("kind in ['policy', 'faq']")
    assert Select.by_fields(Doc, {"text": ("exists", True)}).describe().condition == (
        "text exists"
    )
    assert Select.by_fields(Doc, {"text": ("exists", False)}).describe().condition == (
        "not (text exists)"
    )

    with pytest.raises(TypeError, match="unsupported operator"):
        Select.by_fields({"kind": ("startswith", "po")})


def test_on_accepts_a_by_fields_reaction():
    class PolicyStep(Step):
        produces = (Answer,)

        async def run(self, doc: Doc) -> Answer:
            return Answer(text=doc.text)

    group = Group(
        steps=[PolicyStep()],
        on=Select[Doc].by_fields({"kind": "policy", "text": ("!=", "draft")}),
        name="policy",
    )
    context = Context()
    context.create(Doc(kind="draft", text="d"))
    context.create(Doc(kind="policy", text="p"))
    asyncio.run(Runtime(context, groups=[group]).arun())

    assert [answer.data.text for answer in context.list_artifacts(Answer)] == ["p"]


def test_idempotent_reaction_keeps_the_trigger_type():
    key = ArtifactKey(Answer, prefix="answer", field="text")

    class Build(Step):
        produces = (Answer,)

        async def run(self, doc: Doc) -> Answer:
            return Answer(text=doc.text)

    group = Group(
        steps=[Build()],
        on=Select[Doc].idempotent(key),
        name="build",
    )
    assert [spec.artifact_type for spec in group.consumes or ()] == [Doc]
    assert group.consumes[0].id_of is not None

    context = Context()
    context.create(Doc(kind="policy", text="q"))
    asyncio.run(Runtime(context, groups=[group]).arun())
    assert len(context.list_artifacts(Answer)) == 1

    asyncio.run(Runtime(context, groups=[group]).arun())
    assert len(context.list_artifacts(Answer)) == 1
