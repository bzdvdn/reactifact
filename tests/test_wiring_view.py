"""The reading view: `pipeline.wiring()` and `pipeline.artifacts()`."""

from __future__ import annotations

from pydantic import BaseModel
from reactifact import (
    Group,
    Pipeline,
    StepReaction,
    step,
)
from reactifact.cli import main
from reactifact.contracts import build_wiring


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

    assert steps["classify"].gate == ("Question",)
    assert steps["answer"].gate == ("Intent",)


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
    assert step_view.wake == ("Intent",)
    assert step_view.gate == ("Intent",)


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
    assert "| group | step | wake | gate | reads | produces |" in markdown
    assert "| kind | artifact | produced_by | consumed_by |" in markdown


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
