"""One contract for predicate callables: what each surface receives."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from reactifact import Artifact, Consume, Context
from reactifact._pipeline import Pipeline
from reactifact._step import Select, When, step
from reactifact.selector import Condition


class Doc(BaseModel):
    text: str
    status: str = "ready"


class Out(BaseModel):
    text: str


def _doc() -> Artifact[Doc]:
    return Context().create(Doc(text="hello"))


def test_when_receives_the_artifact_wrapper():
    seen: list[Any] = []

    def predicate(artifact: Artifact[Doc]) -> bool:
        seen.append(artifact)
        return artifact.data.status == "ready"

    when = When(predicate)
    artifact = _doc()

    assert when(artifact) is True
    assert seen == [artifact]
    assert isinstance(seen[0], Artifact)
    assert seen[0].data.text == "hello"


def test_select_when_receives_the_artifact_wrapper():
    seen: list[Any] = []

    def predicate(artifact: Artifact[Doc]) -> bool:
        seen.append(artifact)
        return artifact.data.text == "hello"

    selection = Select[Doc].when(predicate)
    artifact = _doc()

    assert selection.condition is not None
    assert selection.condition(artifact) is True
    assert seen == [artifact]


def test_condition_predicate_receives_the_artifact_wrapper():
    seen: list[Any] = []

    def predicate(artifact: Artifact[Doc]) -> bool:
        seen.append(artifact)
        return artifact.data.status == "ready"

    condition = Condition.predicate(predicate)
    artifact = _doc()

    assert condition(artifact) is True
    assert seen == [artifact]


def test_consume_condition_receives_the_artifact_wrapper():
    seen: list[Any] = []

    def predicate(artifact: Artifact[Doc]) -> bool:
        seen.append(artifact)
        return artifact.data.text == "hello"

    consume = Consume(Doc, condition=predicate)
    artifact = _doc()

    assert consume.matches(artifact) is True
    assert seen == [artifact]


def test_branch_key_receives_the_model_data():
    seen: list[Any] = []

    def key(data: Any) -> str:
        seen.append(data)
        return data.status

    @step
    def handle(doc: Doc) -> Out:
        return Out(text=doc.text)

    pipeline = Pipeline(seed_type=Doc, answer_type=Out, name="branch-contract")
    pipeline.branch(on=Doc, key=key, cases={"ready": handle})
    pipeline.to_application().run(Doc(text="hello"))

    assert seen
    assert all(isinstance(item, Doc) for item in seen)
    assert not any(isinstance(item, Artifact) for item in seen)
