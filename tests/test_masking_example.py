"""The masking example: the wire is pseudonymous, the artifact is not."""

from __future__ import annotations

import pytest
from examples.masking import (
    EMPLOYEES,
    OfflineAnalyst,
    expected_report,
    run_demo,
)
from examples.masking.directory import employee_table
from examples.masking.main import main
from examples.masking.prompts import SYSTEM, build_user

PII_FIELDS = ("name", "email", "phone", "ssn")


def test_no_employee_pii_crosses_the_wire() -> None:
    result = run_demo()

    for employee in EMPLOYEES:
        for field in PII_FIELDS:
            value = getattr(employee, field)
            assert value not in result.wire, value
    assert result.counts == {
        "person": 10,
        "email": 10,
        "phone": 10,
        "us_ssn": 10,
    }
    assert "Engineering" in result.wire  # what the analysis needs stays
    assert "145000" in result.wire


def test_the_application_prompt_does_not_mention_placeholders() -> None:
    assert "[[" not in SYSTEM
    assert "[[" not in build_user(employee_table())


def test_the_wrapper_adds_the_placeholder_hint() -> None:
    result = run_demo()

    assert "Opaque identifiers" in result.wire


def test_the_model_answers_from_placeholders() -> None:
    result = run_demo()

    assert "[[PERSON:EMP-010]]" in result.masked_answer
    assert "Barbara Lindqvist" not in result.masked_answer
    assert "barbara.lindqvist@northwind.example" not in result.masked_answer


def test_the_analysis_is_correct_and_restored() -> None:
    result = run_demo()

    assert "Barbara Lindqvist" in result.answer
    assert "barbara.lindqvist@northwind.example" in result.answer
    assert "+7-495-123-4567" in result.answer
    assert "Engineering — 220000" in result.answer
    assert "120,000" in result.answer
    for marker in ("[[PERSON:", "[[EMAIL:", "[[PHONE:", "[[US_SSN:"):
        assert marker not in result.answer


def test_typed_mode_returns_the_validated_report() -> None:
    result = run_demo(structured=True)

    assert result.report == expected_report()
    assert result.report is not None
    assert result.report.highest.name == "Barbara Lindqvist"
    assert result.report.department == "Engineering"
    assert result.report.average_salary == 120000
    for marker in ("[[PERSON:", "[[EMAIL:", "[[PHONE:", "[[US_SSN:"):
        assert marker not in result.answer


def test_typed_mode_restores_json_values() -> None:
    result = run_demo(structured=True)

    assert '"name": "[[PERSON:EMP-010]]"' in result.masked_answer
    assert "barbara.lindqvist@northwind.example" not in result.masked_answer


def test_main_reports_success(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "no identity or contact data crossed the wire" in out


def test_main_json_reports_success(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json"]) == 0
    out = capsys.readouterr().out
    assert "[check] all fields match the reference" in out
    assert "no identity or contact data crossed the wire" in out


def test_live_mode_explains_a_missing_provider(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("examples.masking.main.from_env", lambda **_: None)

    assert main(["--live"]) == 2
    err = capsys.readouterr().err
    assert "OPENROUTER_API_KEY" in err


def test_live_mode_uses_the_provider_and_restores(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("examples.masking.main.from_env", lambda **_: OfflineAnalyst())

    assert main(["--live"]) == 0
    out = capsys.readouterr().out
    assert "provider:" in out
    assert "Barbara Lindqvist" in out


def test_live_typed_mode_uses_the_provider_and_restores(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("examples.masking.main.from_env", lambda **_: OfflineAnalyst())

    assert main(["--live", "--json"]) == 0
    out = capsys.readouterr().out
    assert "[check] all fields match the reference" in out
    assert "Barbara Lindqvist" in out
