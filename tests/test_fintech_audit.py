"""The fintech_audit example: deterministic figures + an auditable answer."""

import asyncio

from examples.fintech_audit.main import run_pipeline
from examples.fintech_audit.models import AuditAnswer, Spend, Variance
from reactifact.audit import build_report, context_hash, report_to_markdown
from reactifact.capture import CaptureStatus


def test_fintech_audit_computes_figures_and_walks_provenance():
    context = asyncio.run(run_pipeline())

    spend = context.latest(Spend)
    variance = context.latest(Variance)
    answer = context.latest(AuditAnswer)
    assert spend is not None and variance is not None and answer is not None

    assert spend.data.total == 45000.0
    assert spend.data.by_month == {
        "2026-04": 12000.0,
        "2026-05": 15000.0,
        "2026-06": 18000.0,
    }
    assert variance.data.budget == 40000.0
    assert abs(variance.data.pct - 0.125) < 1e-9
    assert variance.data.within_policy is False
    assert answer.data.figures == {"actual": 45000.0, "budget": 40000.0, "pct": 0.125}

    report = build_report(context, answer)
    assert report.answer.data_type == "AuditAnswer"
    assert {"transactions.csv", "budget.csv", "policy.md"} <= set(report.sources)
    assert report.context_sha256 == context_hash(context)
    assert report.code_version
    assert report.hash_algorithm == "sha256"
    assert report.hash_canonicalization == "canonical-json-v1"
    assert "context.version" in report.hash_scope
    assert any(rel[1] == "calculated_from" for rel in report.relations)
    assert any(rel[1] == "materialized_from" for rel in report.relations)
    captures = {capture.locator: capture for capture in report.captures}
    assert {"transactions.csv", "budget.csv", "policy.md"} <= set(captures)
    assert captures["transactions.csv"].status == CaptureStatus.OK
    assert captures["transactions.csv"].raw_sha256
    assert captures["transactions.csv"].extractor is not None
    assert captures["transactions.csv"].extractor.id == "CSVSource"
    assert "## Captures" in report_to_markdown(report)


def test_fintech_audit_is_reproducible():
    first = asyncio.run(run_pipeline())
    second = asyncio.run(run_pipeline())
    assert context_hash(first) == context_hash(second)


def test_audit_report_records_code_model_prompt_and_policy_versions(monkeypatch):
    monkeypatch.setenv("REACTIFACT_CODE_VERSION", "git:abc1234")
    monkeypatch.setenv("REACTIFACT_CODE_VERSION_DIRTY", "true")
    context = asyncio.run(run_pipeline())
    answer = context.latest(AuditAnswer)
    assert answer is not None
    report = build_report(
        context,
        answer,
        model_id="provider/model-1",
        prompt_version="prompt:v2",
        metadata={"policy_version": "policy:v3"},
    )
    assert report.code_version == "git:abc1234"
    assert report.code_version_dirty is True
    assert report.model_id == "provider/model-1"
    assert report.prompt_version == "prompt:v2"
    assert report.metadata["policy_version"] == "policy:v3"
    rendered = report_to_markdown(report)
    assert "code version" in rendered and "git:abc1234" in rendered
    assert "code version dirty: yes" in rendered
    assert "hash canonicalization: canonical-json-v1" in rendered
    assert "policy_version" in rendered


def test_canonicalization_v1_golden_fixture_and_named_registry() -> None:
    import json

    from pydantic import BaseModel
    from reactifact import Context
    from reactifact.audit import (
        CANONICALIZATION_VERSION,
        build_report,
        canonical_json,
        context_hash,
        data_hash,
        register_canonicalizer,
        report_to_markdown,
    )

    class Note(BaseModel):
        text: str

    value = {"b": 1, "a": [True, None, "é"], "c": {"nested": 2}}
    assert CANONICALIZATION_VERSION == "canonical-json-v1"
    assert (
        canonical_json(value) == '{"a": [true, null, "é"], "b": 1, "c": {"nested": 2}}'
    )
    assert (
        data_hash(value)
        == "cc7a313e107b4dfb7dfd8b5df983121d52db4eb39401d54d0a0442f3d0017d5d"
    )

    register_canonicalizer(
        "legacy-test-v0",
        lambda item: json.dumps(item, sort_keys=False, default=str),
    )
    assert data_hash(value, canonicalization="legacy-test-v0") != data_hash(value)

    context = Context()
    note = context.create(Note(text="x"), id="note:1")
    old_hash = context_hash(context, canonicalization="legacy-test-v0")
    assert old_hash != context_hash(context)
    report = build_report(context, note, canonicalization="legacy-test-v0")
    assert report.hash_canonicalization == "legacy-test-v0"
    assert report.context_sha256 == old_hash
    assert "legacy-test-v0" in report_to_markdown(report)

    import pytest

    with pytest.raises(ValueError, match="unknown canonicalization"):
        data_hash(value, canonicalization="missing-v9")
