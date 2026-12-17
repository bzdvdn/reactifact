"""The reading view: `pipeline.wiring()` and `pipeline.artifacts()`."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel
from reactifact import Decision
from reactifact._group import Group, StepReaction
from reactifact._pipeline import Pipeline
from reactifact._step import Select, step
from reactifact.cli import main
from reactifact.contracts import WiringReport, build_wiring
from reactifact.tracing.models import AgentSpan, ArtifactRef, RunTrace, StepRun


class Question(BaseModel):
    text: str


class Intent(BaseModel):
    kind: str


class Answer(BaseModel):
    text: str


class Extra(BaseModel):
    text: str


class BranchAnswer(BaseModel):
    text: str


class Note(BaseModel):
    text: str


class Detail(BaseModel):
    text: str


@step
def classify(question: Question) -> Intent:
    return Intent(kind="pipeline")


@step
def answer(intent: Intent, question: Question) -> Answer:
    return Answer(text=f"{question.text}:{intent.kind}")


@step
def extra(intent: Intent) -> Extra:
    return Extra(text=intent.kind)


def _pipeline() -> Pipeline:
    pipeline = Pipeline(
        seed_type=Question,
        answer_type=Answer,
        extra_terminal_types=[Extra],
        name="qa",
    )
    pipeline.on(Question, classify, name="classify")
    pipeline.on(Intent, answer, name="answer")
    pipeline.on(Intent, extra, name="extra")
    return pipeline


def test_wiring_lists_steps_and_their_contracts():
    report = _pipeline().wiring()
    steps = {item.step: item for item in report.steps}

    assert list(steps) == ["classify", "answer", "extra"]
    assert steps["classify"].wake == ("Question",)
    assert steps["classify"].reads == ("Question",)
    assert steps["classify"].gate == ("implicit",)
    assert steps["classify"].gate_source == "implicit"
    assert steps["classify"].produces == ("Intent",)
    assert steps["answer"].reads == ("Intent", "Question")
    assert steps["answer"].produces == ("Answer",)


def test_wiring_artifact_inventory_marks_seed_and_terminal():
    artifacts = {item.name: item for item in _pipeline().artifacts()}

    assert artifacts["Question"].kind == "seed"
    assert artifacts["Question"].produced_by == ()
    assert artifacts["Question"].consumed_by == ("classify", "answer")

    assert artifacts["Intent"].kind == "internal"
    assert artifacts["Intent"].produced_by == ("classify",)
    assert artifacts["Intent"].consumed_by == ("answer", "extra")

    assert artifacts["Answer"].kind == "terminal"
    assert artifacts["Answer"].produced_by == ("answer",)
    assert artifacts["Extra"].kind == "terminal"


def test_explicit_select_keeps_its_required_flag():
    @step(select=Select[Question].on_create())
    def collect(question: Question) -> Intent:
        return Intent(kind=question.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Intent, name="collect")
    pipeline.on(Question, collect, name="collect")

    (view,) = pipeline.wiring(validate=False).steps
    assert view.reads == ("Question [artifact_created]",)


def test_wiring_shows_a_step_reaction_as_the_gate():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="qa")
    pipeline.on(
        Question,
        Group(
            steps=[
                StepReaction(classify, on=Question),
                StepReaction(answer, on=Intent),
            ],
            on=[Question, Intent],
            name="flow",
        ),
    )

    steps = {item.step: item for item in pipeline.wiring().steps}

    assert steps["classify"].gate == ("Question (reaction)",)
    assert steps["classify"].gate_source == "reaction"
    assert steps["answer"].gate == ("Intent (reaction)",)


def test_wiring_shows_a_branch_step_gated_by_the_branch_event():
    @step
    def branch_answer(intent: Intent) -> BranchAnswer:
        return BranchAnswer(text=intent.kind)

    pipeline = Pipeline(seed_type=Intent, answer_type=BranchAnswer, name="branch")
    pipeline.branch(
        on=Intent,
        key=lambda data: data.kind,
        cases={"pipeline": branch_answer},
    )

    (step_view,) = pipeline.wiring().steps
    assert step_view.wake == ("Intent[case=pipeline]",)
    assert step_view.gate == ("branch:pipeline",)
    assert step_view.branch == "branch"
    assert step_view.case == "pipeline"


def test_step_signature_is_the_compact_form():
    signature = classify.signature()

    assert signature == "classify: Question -> Intent"


def test_wiring_text_and_markdown_are_rendered():
    report = _pipeline().wiring()
    text = report.to_text()
    markdown = report.to_markdown()

    assert "Steps" in text
    assert "Artifacts" in text
    assert "classify" in text
    assert (
        "| group | step | wake | gate | reads | produces | deletes | scope |"
        in markdown
    )
    assert "| kind | artifact | produced_by | consumed_by |" in markdown


def test_reads_mark_required_optional_and_many():
    @step
    def detail(
        intent: Intent,
        notes: list[Note],
        answer: Answer | None,
    ) -> Detail:
        return Detail(text=intent.kind)

    pipeline = Pipeline(
        seed_type=Intent,
        answer_type=Detail,
        extra_seed_types=[Note, Answer],
        name="markers",
    )
    pipeline.on(Intent, detail, name="detail")

    (view,) = pipeline.wiring(validate=False).steps
    assert view.reads == ("Intent", "Note[]", "Answer?")


def test_wiring_shows_deletes_kind_and_scope():
    @step(produces=(), deletes=(Note,), scope="query_id")
    def cleanup(intent: Intent) -> None:
        return None

    pipeline = Pipeline(seed_type=Intent, answer_type=Intent, name="cleanup")
    pipeline.on(Intent, cleanup, name="cleanup")

    (view,) = pipeline.wiring(validate=False).steps
    assert view.kind == "function"
    assert view.deletes == ("Note",)
    assert view.scope == "query_id"


def test_wiring_marks_validation_issues():
    @step
    def needs_note(note: Note) -> Answer:
        return Answer(text=note.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="broken")
    pipeline.on(
        Question,
        Group(steps=[classify, needs_note], on=[Question], name="flow"),
    )

    report = pipeline.wiring()

    assert report.issues
    assert any("!!" in issue for issue in report.issues)
    assert any("!!" in issue for step in report.steps for issue in step.issues)
    assert any(
        "!!" in issue for artifact in report.artifacts for issue in artifact.issues
    )
    assert "Issues" in report.to_text()
    assert "!!" in report.to_markdown()


def test_wiring_validate_false_skips_issues():
    pipeline = Pipeline(seed_type=Question, answer_type=Answer, name="broken")
    pipeline.on(
        Question,
        Group(steps=[classify, answer], on=[Question], name="flow"),
    )

    report = pipeline.wiring(validate=False)

    assert report.issues == ()
    assert all(not step.issues for step in report.steps)


def test_wiring_queries_and_artifact_flow():
    report = _pipeline().wiring()

    intent = report.artifact("Intent")
    assert intent.produced_by == ("classify",)
    assert intent.required_by == ("answer", "extra")
    assert "produced by" in intent.to_text()

    why = report.why("answer")
    assert "Answer" in why
    assert "reads:" in why
    assert "produces:" in why

    mermaid = report.to_mermaid()
    assert mermaid.startswith("flowchart LR")
    assert 'Intent["Intent"]' in mermaid
    assert "Question -->|classify| Intent" in mermaid

    with pytest.raises(KeyError):
        report.artifact("Missing")
    with pytest.raises(KeyError):
        report.why("missing")


def test_pipeline_artifact_mermaid_is_artifact_first():
    mermaid = _pipeline().artifact_mermaid()

    assert mermaid.startswith("flowchart LR")
    assert "Question -->|classify| Intent" in mermaid
    # A seed read by a non-waking step is still an input edge.
    assert "Question -->|answer| Answer" in mermaid


def test_wiring_snapshot_roundtrip():
    report = _pipeline().wiring(validate=False)
    payload = report.to_dict()

    restored = WiringReport.from_dict(payload)

    assert restored.to_dict() == payload


def test_wiring_filter_and_diff():
    report = _pipeline().wiring(validate=False)

    narrow = report.filter(group="answer")
    assert [item.step for item in narrow.steps] == ["answer"]
    assert "Answer" in {item.name for item in narrow.artifacts}

    by_artifact = report.filter(artifact="Intent")
    assert {item.step for item in by_artifact.steps} == {"classify", "answer", "extra"}
    assert [item.name for item in by_artifact.artifacts] == ["Intent"]

    assert report.diff(report).empty
    diff = report.diff(narrow)
    assert "- step" in diff.to_text()
    assert diff.to_dict()["changes"]
    assert report.to_dict()["schema_version"] == 1


def test_wiring_overlay_marks_ran_and_missing_steps():
    report = _pipeline().wiring(validate=False)
    trace = RunTrace(
        spans=[
            AgentSpan(
                agent="classify",
                event_artifact_type="Question",
                produces=[StepRun(name="classify")],
                writes=[ArtifactRef(artifact_id="i", data_type="Intent")],
            )
        ]
    )

    overlay = report.overlay(trace)
    steps = {item.step: item for item in overlay.steps}

    assert steps["classify"].ran is True
    assert steps["classify"].trigger == "Question"
    assert steps["classify"].produced == ("Intent",)
    assert steps["answer"].ran is False
    assert "Answer" in overlay.missing
    assert "✓" in overlay.to_text()
    assert "✗" in overlay.to_text()


def test_wiring_overlay_includes_skip_reasons():
    report = _pipeline().wiring(validate=False)
    trace = RunTrace(
        spans=[],
        decisions=[
            Decision(
                code="skipped_gate",
                agent="answer",
                step="answer",
                reason="event_mismatch",
            )
        ],
    )

    overlay = report.overlay(trace)
    step = next(item for item in overlay.steps if item.step == "answer")

    assert step.ran is False
    assert step.skipped == ("skipped_gate: event_mismatch",)
    assert "skipped=skipped_gate: event_mismatch" in overlay.to_text()
    assert overlay.to_dict()["steps"]


def test_pipeline_caches_the_validated_wiring_after_finalize():
    pipeline = _pipeline()
    pipeline.to_application()

    assert pipeline.wiring() is pipeline.wiring()


def test_build_wiring_can_infer_seed_and_terminal_roles():
    report = build_wiring(_pipeline().groups, infer_roles=True)
    artifacts = {item.name: item for item in report.artifacts}

    assert artifacts["Question"].kind == "seed"
    assert artifacts["Answer"].kind == "terminal"
    assert artifacts["Intent"].kind == "internal"


def test_contracts_cli_table_format(capsys):
    code = main(["contracts", "tests.cli_agents_fixture:GROUPS", "--format", "table"])

    assert code == 0
    out = capsys.readouterr().out
    assert "group" in out
    assert "make" in out
    assert "In" in out
    assert "Out" in out

    code = main(
        [
            "contracts",
            "tests.cli_agents_fixture:GROUPS",
            "--format",
            "table",
            "--group",
            "make",
        ]
    )
    assert code == 0
    assert "make" in capsys.readouterr().out


def test_wiring_schema_matches_the_snapshot():
    report = _pipeline().wiring()
    schema = WiringReport.schema()
    payload = report.to_dict()

    assert schema["properties"]["schema_version"]["const"] == 1
    assert payload["schema_version"] == 1
    assert set(schema["$defs"]) == {"step", "artifact"}

    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator(schema).validate(payload)

    assert json.loads(report.to_json()) == payload
