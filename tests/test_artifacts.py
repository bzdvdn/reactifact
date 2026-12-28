from pydantic import BaseModel
from reactifact import Context
from reactifact.artifacts import Artifact


class Person(BaseModel):
    name: str
    age: int
    address: dict = {}


class BaseRecord(BaseModel):
    name: str


class ChildRecord(BaseRecord):
    extra: int = 0


class OtherRecord(BaseModel):
    name: str


def test_create_artifact():
    person = Person(name="Alice", age=30)
    artifact = Artifact(data=person)
    assert artifact.data.name == "Alice"
    assert artifact.data.age == 30
    assert artifact.version == 0


def test_update_artifact():
    person_v1 = Person(name="Alice", age=30)
    context = Context()
    created = context.create(person_v1)

    person_v2 = Person(name="Alice", age=31)
    updated = context.update(created.id, person_v2)
    assert updated is not None

    assert updated.data.age == 31
    assert updated.version == 1
    versions = context.version_history(created.id)
    assert len(versions) == 2
    assert versions[0].data.age == 30
    assert versions[0].data.name == "Alice"
    assert versions[1].data.age == 31


def test_history_is_immutable():
    context = Context()
    created = context.create(Person(name="Bob", age=25))
    context.update(created.id, Person(name="Bob", age=26))

    history = context.version_history(created.id)
    history.clear()
    assert len(context.version_history(created.id)) == 2


def test_list_artifacts_preserves_creation_order_across_subclasses():
    context = Context()
    context.create(BaseRecord(name="first"), id="first")
    context.create(OtherRecord(name="other"), id="other")
    context.create(ChildRecord(name="second", extra=1), id="second")
    context.update("first", ChildRecord(name="first-updated", extra=2))

    assert [a.id for a in context.list_artifacts(BaseRecord)] == ["first", "second"]
    assert [a.id for a in context.list_artifacts(ChildRecord)] == ["first", "second"]
    assert [a.id for a in context.list_artifacts()] == ["first", "other", "second"]


def test_artifact_versions():
    context = Context()
    created = context.create(Person(name="Alice", age=30, address={"city": "NY"}))
    context.update(created.id, Person(name="Alice", age=31, address={"city": "LA"}))

    first = context.artifact_version(created.id, 0)
    second = context.artifact_version(created.id, 1)
    assert first is not None
    assert second is not None
    assert first.data.age == 30
    assert first.data.address == {"city": "NY"}
    assert second.data.age == 31
    assert second.data.address == {"city": "LA"}
    assert context.artifact_version(created.id, 2) is None
