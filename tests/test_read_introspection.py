"""`Select` introspection and the declarative condition tree."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import ArtifactKey, Consume, Context, EventType
from reactifact._group import Group
from reactifact._step import Select, Step
from reactifact.selector import Condition


class Doc(BaseModel):
    key: str = ""
    status: str = "draft"
    kind: str = "note"
    score: int = 0


class Answer(BaseModel):
    query_id: str
    text: str


def test_by_field_condition_is_structured_and_describable():
    read = Select.by_field(Doc, "status", "ready")

    assert isinstance(read.condition, Condition)
    assert read.condition.describe() == "status == 'ready'"

    spec = read.describe()
    assert spec.artifact == "Doc"
    assert spec.kind == "read"
    assert spec.condition == "status == 'ready'"
    assert spec.condition_data == {
        "op": "eq",
        "field": "status",
        "value": "ready",
    }
    assert spec.events == (
        EventType.ARTIFACT_CREATED.value,
        EventType.ARTIFACT_UPDATED.value,
    )
    assert spec.read_only is False


def test_condition_tree_filters_artifacts():
    read = Select[Doc].where(
        Condition.all_of(
            Condition.equals("status", "ready"),
            Condition.not_(Condition.in_("kind", ["draft", "tmp"])),
            Condition.exists("score"),
        )
    )
    context = Context()
    context.create(Doc(status="ready", kind="final", score=1))
    context.create(Doc(status="ready", kind="draft", score=1))
    context.create(Doc(status="draft", kind="final", score=1))

    found = read.collect(context)

    assert len(found) == 1
    assert found[0].data.kind == "final"
    assert read.condition.describe() == (
        "(status == 'ready') and (not (kind in ['draft', 'tmp'])) and (score exists)"
    )


def test_where_wraps_an_opaque_predicate():
    read = Select.where(
        Doc, Condition.predicate(lambda a: a.data.score > 0, label="score > 0")
    )
    context = Context()
    context.create(Doc(score=1))
    context.create(Doc(score=0))

    assert len(read.collect(context)) == 1
    assert read.describe().condition == "score > 0"


def test_read_spec_reports_advanced_and_read_only_forms():
    key = ArtifactKey(Answer, prefix="answer", field="query_id")

    idempotent = Select.idempotent(key).describe()
    assert idempotent.kind == "idempotent"
    assert idempotent.artifact == "Answer"

    deleted = Select.after_delete(Doc).describe()
    assert deleted.events == (EventType.ARTIFACT_DELETED.value,)

    read_only = Select.from_consume(Consume(Doc, wakes=False)).describe()
    assert read_only.kind == "read_only"
    assert read_only.read_only is True


def test_step_and_contract_introspection_show_reads_and_conditions():
    class Drafts(Step):
        select = (Select.by_field(Doc, "status", "ready"),)
        produces = (Answer,)

        async def run(self, doc: Doc) -> Answer:
            return Answer(query_id="q", text=doc.kind)

    from reactifact.contracts import describe_contracts

    step = Drafts()
    assert step.inputs[0].describe().condition == "status == 'ready'"

    report = describe_contracts([Group("drafts", steps=[step])])
    contract = report.agents[0].steps[0]
    assert contract.reads[0].condition == "status == 'ready'"
    assert contract.consumes[0].condition == "status == 'ready'"
