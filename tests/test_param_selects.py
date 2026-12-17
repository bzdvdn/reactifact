"""Per-parameter `selects={name: Select}` input contracts."""

from __future__ import annotations

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel
from reactifact import Consume, Context, Progress, RuntimeResources
from reactifact._group import Group
from reactifact._step import Select, Step, step
from reactifact.runtime import Runtime


class Doc(BaseModel):
    kind: str
    text: str


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


class Settings(BaseModel):
    prefix: str = "prod"


class Clock:
    pass


def run_step(step_obj: Step, *types: type[BaseModel]) -> Context:
    ctx = Context()
    for model_type in types:
        if model_type is Doc:
            ctx.create(Doc(kind="draft", text="draft"))
            ctx.create(Doc(kind="policy", text="policy"))
            ctx.create(Doc(kind="faq", text="faq"))
        elif model_type is Question:
            ctx.create(Question(text="question"))
        else:
            ctx.create(model_type())
    runtime = Runtime(
        ctx,
        groups=[Group(steps=[step_obj], on=[Consume(t) for t in types], name="s")],
    )
    asyncio.run(runtime.arun())
    return ctx


def test_selects_mapping_filters_two_parameters_of_the_same_type():
    @step(
        selects={
            "policy": Select[Doc].by_field("kind", "policy"),
            "faq": Select[Doc].by_field("kind", "faq"),
        },
        produces=Answer,
    )
    async def pick(policy: Doc, faq: Doc) -> Answer:
        return Answer(text=f"{policy.text}/{faq.text}")

    ctx = run_step(pick, Doc)

    assert ctx.latest(Answer).data.text == "policy/faq"


def test_selects_mapping_works_on_a_class_step():
    class Pick(Step):
        produces = (Answer,)

        def __init__(self):
            super().__init__(selects={"policy": Select[Doc].by_field("kind", "policy")})

        async def run(self, policy: Doc) -> Answer:
            return Answer(text=policy.text)

    ctx = run_step(Pick(), Doc)

    assert ctx.latest(Answer).data.text == "policy"


def test_selects_mapping_is_not_a_class_attribute():
    with pytest.raises(TypeError, match="derived input contract"):

        class Pick(Step):
            selects = {"policy": Select[Doc].by_field("kind", "policy")}
            produces = (Answer,)

            async def run(self, policy: Doc) -> Answer:
                return Answer(text=policy.text)

        Pick()


def test_selects_mapping_keeps_optional_and_collection_shapes():
    @step(
        selects={
            "docs": Select[Doc].where(lambda artifact: artifact.data.kind != "draft"),
        },
        produces=Answer,
    )
    async def pick(docs: list[Doc]) -> Answer:
        return Answer(text=",".join(doc.text for doc in docs))

    ctx = run_step(pick, Doc)

    assert ctx.latest(Answer).data.text == "policy,faq"


def test_selects_mapping_keeps_unlisted_typed_inputs():
    @step(
        selects={"policy": Select[Doc].by_field("kind", "policy")},
        produces=Answer,
    )
    async def pick(
        policy: Doc,
        question: Question,
        faq: Annotated[Doc, Select[Doc].by_field("kind", "faq")],
        latest: Doc,
        docs: list[Doc],
    ) -> Answer:
        return Answer(
            text=(f"{policy.text}|{question.text}|{faq.text}|{latest.text}|{len(docs)}")
        )

    ctx = run_step(pick, Doc, Question)

    # `latest` is an unlisted scalar Doc: a scalar read prefers the trigger
    # when its type matches, which is the existing typed-input behaviour.
    assert ctx.latest(Answer).data.text == "policy|question|faq|policy|3"


def test_selects_mapping_unlisted_optional_input_is_none():
    @step(
        selects={"policy": Select[Doc].by_field("kind", "policy")},
        produces=Answer,
    )
    async def pick(policy: Doc, question: Question | None) -> Answer:
        return Answer(text=f"{policy.text}|{question.text if question else 'none'}")

    ctx = run_step(pick, Doc)

    assert ctx.latest(Answer).data.text == "policy|none"


def test_selects_mapping_keeps_unlisted_resources():
    resources = RuntimeResources()
    resources.register(Clock, Clock())

    @step(
        selects={"policy": Select[Doc].by_field("kind", "policy")},
        produces=Answer,
    )
    async def pick(policy: Doc, clock: Clock) -> Answer:
        return Answer(text=policy.text)

    ctx = Context(resources=resources)
    ctx.create(Doc(kind="draft", text="draft"))
    ctx.create(Doc(kind="policy", text="policy"))
    runtime = Runtime(ctx, groups=[Group(steps=[pick], on=[Consume(Doc)], name="s")])
    asyncio.run(runtime.arun())

    assert ctx.latest(Answer).data.text == "policy"


def test_selects_mapping_rejects_an_unknown_parameter():
    with pytest.raises(TypeError, match="unknown parameter"):

        @step(selects={"missing": Select[Doc].by_field("kind", "policy")})
        async def pick(doc: Doc) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_rejects_a_collaborator():
    with pytest.raises(TypeError, match="collaborator"):

        @step(selects={"progress": Select[Doc]})
        async def pick(doc: Doc, progress: Progress) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_rejects_a_type_mismatch():
    with pytest.raises(TypeError, match="annotated Doc"):

        @step(selects={"doc": Select[Question].by_field("text", "q")})
        async def pick(doc: Doc) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_rejects_a_multi_type_union():
    with pytest.raises(TypeError, match="one artifact type"):

        @step(selects={"item": Select[Doc].by_field("kind", "policy")})
        async def pick(item: Doc | Question) -> Answer:
            return Answer(text=item.text)


def test_selects_mapping_rejects_annotated_select_conflict():
    with pytest.raises(TypeError, match="keep one"):

        @step(selects={"doc": Select[Doc].by_field("kind", "policy")})
        async def pick(
            doc: Annotated[Doc, Select[Doc].by_field("kind", "faq")],
        ) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_and_select_are_mutually_exclusive():
    with pytest.raises(TypeError, match="not both"):

        @step(
            select=Select[Doc],
            selects={"doc": Select[Doc].by_field("kind", "policy")},
        )
        async def pick(doc: Doc) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_rejects_a_non_select_value():
    with pytest.raises(TypeError, match="must be a Select"):

        @step(selects={"doc": Doc})  # type: ignore[dict-item]
        async def pick(doc: Doc) -> Answer:
            return Answer(text=doc.text)


def test_selects_mapping_rejects_a_registered_pydantic_resource_at_runtime():
    resources = RuntimeResources()
    resources.register(Settings, Settings())

    @step(selects={"settings": Select[Settings].read_only()}, produces=Answer)
    async def pick(doc: Doc, settings: Settings) -> Answer:
        return Answer(text=settings.prefix)

    ctx = Context(resources=resources)
    ctx.create(Doc(kind="policy", text="policy"))
    runtime = Runtime(
        ctx,
        groups=[Group(steps=[pick], on=[Consume(Doc)], name="s")],
    )

    with pytest.raises(TypeError, match="registered resource"):
        asyncio.run(runtime.arun())
