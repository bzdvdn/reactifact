"""Static agent-contract validation (`validate_contracts`)."""

from __future__ import annotations

from typing import NewType

import pytest
from pydantic import BaseModel
from reactifact import Budget, Consume, Injected, ValidationError, validate_contracts
from reactifact._group import Group, StepReaction
from reactifact._pipeline import Pipeline
from reactifact._step import Step, step
from reactifact.consume import JoinConsume


class Question(BaseModel):
    text: str


class Middle(BaseModel):
    text: str


class Final(BaseModel):
    text: str


class ProducerStep(Step):
    select = (Question,)
    produces = (Middle,)

    async def run(self, item: Question) -> Middle:
        return Middle(text=item.text)


class ConsumerStep(Step):
    select = (Middle,)
    produces = (Final,)

    async def run(self, item: Middle) -> Final:
        return Final(text=item.text)


def _producer() -> Group:
    return Group("producer", steps=[ProducerStep()])


def _consumer() -> Group:
    return Group("consumer", steps=[ConsumerStep()])


def test_valid_contracts_are_clean():
    report = validate_contracts(
        groups=[_producer(), _consumer()],
        seeds=[Question],
        terminal=[Final],
    )

    assert report.ok is True
    assert report.errors == []
    assert report.warnings == []
    assert report.render() == "reactifact validate: ok"


def test_unknown_input_is_an_error():
    report = validate_contracts(
        groups=[_consumer()], seeds=[Question], terminal=[Final]
    )

    assert report.ok is False
    assert [issue.code for issue in report.errors] == ["unknown_input"]
    assert "Middle" in report.errors[0].message
    with pytest.raises(ValidationError):
        report.raise_for_errors()


def test_dead_output_is_a_warning_unless_terminal():
    report = validate_contracts(groups=[_producer()], seeds=[Question], terminal=[])

    assert report.ok is True
    assert any(issue.code == "dead_output" for issue in report.warnings)

    clean = validate_contracts(
        groups=[_producer()], seeds=[Question], terminal=[Middle]
    )
    assert clean.warnings == []


def test_read_only_step_input_keeps_an_artifact_alive():
    """An explicit agent `consumes` must not hide read-only step inputs."""

    class ReadsMiddle(Step):
        select = (Question, Middle)
        produces = (Final,)

        async def run(self, question: Question, middle: Middle) -> Final:
            return Final(text=f"{question.text}:{middle.text}")

    reader = Group(
        Group(
            "reader",
            steps=[ReadsMiddle()],
        ),
        on=[Consume(Question)],
    )
    report = validate_contracts(
        groups=[_producer(), reader],
        seeds=[Question],
        terminal=[Final],
    )

    assert report.ok is True
    assert [issue.code for issue in report.warnings] == []


def test_read_only_step_input_still_needs_a_producer():
    class ReadsMissing(Step):
        select = (Question, Middle)
        produces = (Final,)

        async def run(self, question: Question, middle: Middle) -> Final:
            return Final(text=f"{question.text}:{middle.text}")

    reader = Group(
        Group(
            "reader",
            steps=[ReadsMissing()],
        ),
        on=[Consume(Question)],
    )
    report = validate_contracts(
        groups=[reader],
        seeds=[Question],
        terminal=[Final],
    )

    assert report.ok is False
    assert [issue.code for issue in report.errors] == ["unknown_input"]
    assert "Middle" in report.errors[0].message


def test_never_scheduled_ignores_read_only_reads():
    class ReadOnly(Step):
        select = (Consume(Question, wakes=False),)
        produces = (Final,)

        async def run(self, question: Question) -> Final:
            return Final(text=question.text)

    report = validate_contracts(
        groups=[Group("readonly", steps=[ReadOnly()])],
        seeds=[Question],
        terminal=[Final],
    )

    assert any(issue.code == "never_scheduled" for issue in report.warnings)


def test_duplicate_agent_names_are_errors():
    report = validate_contracts(
        groups=[_producer(), _producer()],
        seeds=[Question],
        terminal=[Middle],
    )

    assert report.ok is False
    assert any(issue.code == "duplicate_agent" for issue in report.errors)


def test_cycle_without_budget_is_a_warning():
    class CycleStep(Step):
        select = (Middle,)
        produces = (Question,)

        async def run(self, item: Middle) -> Question:
            return Question(text=item.text)

    cycle = Group("cycle", steps=[CycleStep()])
    report = validate_contracts(
        groups=[_producer(), cycle],
        seeds=[Question],
        terminal=[Middle],
    )

    assert any(issue.code == "cycle" for issue in report.warnings)


def test_correlated_consume_requires_all_parts():
    class Join(Step):
        select = (JoinConsume(Question, Middle, key=lambda item: item.text),)
        produces = (Final,)

        async def run(self, item: Question) -> Final:
            return Final(text=item.text)

    agent = Group("join", steps=[Join()])
    report = validate_contracts(
        groups=[agent],
        seeds=[Question, Middle],
        terminal=[Final],
    )

    assert report.ok is True


def test_validate_contracts_accepts_raw_steps():
    report = validate_contracts(
        steps=[ProducerStep(), ConsumerStep()],
        seeds=[Question],
        terminal=[Final],
    )
    assert report.ok is True
    assert report.warnings == []


def test_validate_contracts_merges_steps_and_groups_in_order():
    report = validate_contracts(
        steps=[ProducerStep()],
        groups=[_consumer()],
        seeds=[Question],
        terminal=[Final],
    )
    assert report.ok is True


def test_validate_contracts_rejects_wrong_types():
    with pytest.raises(TypeError, match="steps= accepts Step"):
        validate_contracts(steps=[_producer()])
    with pytest.raises(TypeError, match="accepts a Group"):
        validate_contracts(groups=[ProducerStep()])


def test_optional_read_guard_does_not_create_a_cycle():
    class GuardStep(Step):
        produces = (Middle,)

        async def run(self, middle: Middle | None) -> Middle:
            return Middle(text=middle.text if middle else "new")

    guard = Group("guard", steps=[GuardStep()], on=[Consume(Question)])
    report = validate_contracts(
        groups=[_producer(), guard],
        seeds=[Question],
        terminal=[Middle],
    )

    assert not any(issue.code == "cycle" for issue in report.warnings)


def test_cycle_with_a_bounded_budget_is_not_a_warning():
    class CycleStep(Step):
        select = (Middle,)
        produces = (Question,)

        async def run(self, item: Middle) -> Question:
            return Question(text=item.text)

    report = validate_contracts(
        groups=[_producer(), Group("cycle", steps=[CycleStep()])],
        seeds=[Question],
        terminal=[Middle],
        budget=Budget(max_runs=5),
    )

    assert not any(issue.code == "cycle" for issue in report.warnings)


def test_allow_cycles_declares_expected_loops():
    class CycleStep(Step):
        select = (Middle,)
        produces = (Question,)

        async def run(self, item: Middle) -> Question:
            return Question(text=item.text)

    agents = [_producer(), Group("cycle", steps=[CycleStep()])]

    partial = validate_contracts(
        groups=agents,
        seeds=[Question],
        terminal=[Middle],
        allow_cycles=[Question],
    )
    expected = validate_contracts(
        groups=agents,
        seeds=[Question],
        terminal=[Middle],
        allow_cycles=[Question, Middle],
    )

    assert any(issue.code == "cycle" for issue in partial.warnings)
    assert not any(issue.code == "cycle" for issue in expected.warnings)


def test_step_gate_partly_outside_on_is_flagged():
    @step(produces=Final)
    def read_middle(middle: Middle) -> Final:
        return Final(text=middle.text)

    agent = Group(
        steps=[StepReaction(read_middle, on=[Middle, Question])],
        on=[Middle],
    )
    report = validate_contracts(
        groups=[agent], seeds=[Question, Middle], terminal=[Final]
    )

    assert any(issue.code == "step_gate_not_in_on" for issue in report.warnings)


def test_step_with_only_unwoken_gated_inputs_is_flagged():
    @step(produces=Final)
    def read_middle(middle: Middle) -> Final:
        return Final(text=middle.text)

    agent = Group(steps=[read_middle], on=[Consume(Question)])
    report = validate_contracts(
        groups=[agent], seeds=[Question, Middle], terminal=[Final]
    )

    assert any(issue.code == "step_unreachable" for issue in report.errors)
    assert not any(issue.code == "step_unreachable" for issue in report.warnings)


def test_groups_is_canonical_and_agents_is_an_alias():
    groups_report = validate_contracts(
        groups=[_producer()], seeds=[Question], terminal=[Middle]
    )
    agents_report = validate_contracts(
        groups=[_producer()], seeds=[Question], terminal=[Middle]
    )
    assert groups_report.to_dict() == agents_report.to_dict()

    with pytest.raises(TypeError, match="unexpected keyword argument 'agents'"):
        validate_contracts(
            groups=[_producer()],
            agents=[_producer()],  # type: ignore[call-arg]
        )


def test_pipeline_validate_can_suppress_cycle_warnings_for_quick_checks():
    class CycleStep(Step):
        select = (Middle,)
        produces = (Question,)

        async def run(self, item: Middle) -> Question:
            return Question(text=item.text)

    pipeline = Pipeline(seed_type=Question, answer_type=Middle)
    pipeline.on(Question, ProducerStep(), name="produce")
    pipeline.on(Middle, CycleStep(), name="cycle")

    noisy = pipeline.validate()
    assert any(issue.code == "cycle" for issue in noisy.warnings)

    quiet = pipeline.validate(allow_cycles=True)
    assert not any(issue.code == "cycle" for issue in quiet.warnings)


def test_per_step_reactions_do_not_create_a_group_self_cycle():
    @step
    def produce_middle(question: Question) -> Middle:
        return Middle(text=question.text)

    @step
    def consume_middle(middle: Middle) -> Final:
        return Final(text=middle.text)

    group = Group(
        steps=[
            StepReaction(produce_middle, on=Question),
            StepReaction(consume_middle, on=Middle),
        ],
        name="flow",
    )
    report = validate_contracts(groups=[group], seeds=[Question], terminal=[Final])

    assert not any(issue.code == "cycle" for issue in report.warnings)


def test_explicit_group_wake_on_its_own_output_is_a_self_wake():
    class SelfWakeStep(Step):
        produces = (Middle,)

        async def run(self) -> Middle:
            return Middle(text="again")

    agent = Group(steps=[SelfWakeStep()], on=[Middle], name="self")
    report = validate_contracts(groups=[agent], seeds=[Middle], terminal=[Middle])

    assert any(issue.code == "self_wake" for issue in report.warnings)

    allowed = validate_contracts(
        groups=[agent],
        seeds=[Middle],
        terminal=[Middle],
        allow_cycles=[Middle],
    )
    assert not any(issue.code == "self_wake" for issue in allowed.warnings)


def test_a_required_read_filters_the_self_wake_event():
    agent = Group(steps=[ProducerStep()], on=[Middle], name="producer")
    report = validate_contracts(groups=[agent], seeds=[Question], terminal=[Middle])

    assert not any(issue.code == "self_wake" for issue in report.warnings)


class Settings(BaseModel):
    endpoint: str = "x"


class BareSettingsStep(Step):
    produces = (Final,)

    async def run(self, settings: Settings) -> Final:
        return Final(text=settings.endpoint)


class InjectedSettingsStep(Step):
    produces = (Final,)

    async def run(self, settings: Injected[Settings]) -> Final:
        return Final(text=settings.endpoint)


def test_bare_pydantic_model_is_an_artifact_unless_seeded():
    """Static validation cannot see RuntimeResources: a bare model is data."""

    report = validate_contracts(steps=[BareSettingsStep()])

    assert [issue.code for issue in report.errors] == ["unknown_input"]

    seeded = validate_contracts(steps=[BareSettingsStep()], resource_types=[Settings])
    assert seeded.errors == []


def test_injected_pydantic_model_is_a_resource_not_an_artifact():
    report = validate_contracts(steps=[InjectedSettingsStep()])

    assert not any(issue.code == "unknown_input" for issue in report.issues)


Providers = NewType("Providers", list[str])


class BareNewTypeStep(Step):
    produces = (Final,)

    async def run(self, providers: Providers) -> Final:
        return Final(text=",".join(providers))


class InjectedNewTypeStep(Step):
    produces = (Final,)

    async def run(self, providers: Injected[Providers]) -> Final:
        return Final(text=",".join(providers))


def test_bare_newtype_is_a_service_not_an_artifact():
    """A NewType is a type-level key; validation must not demand a producer."""

    report = validate_contracts(steps=[BareNewTypeStep()])

    assert not any(issue.code == "unknown_input" for issue in report.issues)


def test_injected_newtype_is_a_resource_not_an_artifact():
    report = validate_contracts(steps=[InjectedNewTypeStep()])

    assert not any(issue.code == "unknown_input" for issue in report.issues)
