"""Typed artifact expectations: pre-registered manifest, block and flag modes."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    Context,
    Expectation,
    ExpectationAction,
    ExpectationManifest,
    ExpectationOp,
    ExpectationResult,
    ExpectationViolation,
    Flow,
    build_expectation_manifest,
    evaluate_expectation,
)
from reactifact.artifacts import Artifact
from reactifact.audit import build_report, report_to_markdown


class Request(BaseModel):
    amount: float = 10.0


class Payment(BaseModel):
    amount: float
    currency: str = "USD"


def _payment_flow(expectation: Expectation, action: ExpectationAction) -> Flow:
    flow = Flow("payments")
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    out = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=action,
    )
    flow.output(out)
    return flow


def test_expectation_manifest_is_deterministic_and_rejects_duplicate_ids() -> None:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
        description="refunds are positive",
    )
    assert expectation.artifact_type == "Payment"
    manifest = build_expectation_manifest([expectation])
    assert (
        manifest.manifest_sha256
        == build_expectation_manifest([expectation]).manifest_sha256
    )
    assert manifest.to_dict()["manifest_sha256"] == manifest.manifest_sha256

    changed = expectation.model_copy(update={"value": 100})
    assert (
        build_expectation_manifest([changed]).manifest_sha256
        != manifest.manifest_sha256
    )
    with pytest.raises(ValueError, match="duplicate expectation"):
        build_expectation_manifest([expectation, expectation])


def test_expectation_ops_and_dotted_paths() -> None:
    class Inner(BaseModel):
        score: float
        tags: list[str]

    class Doc(BaseModel):
        inner: Inner
        text: str

    artifact = Artifact(
        Doc(inner=Inner(score=0.8, tags=["ok", "audited"]), text="refund policy"),
        id="doc:1",
    )

    def check(**kwargs: object) -> bool | None:
        expectation = Expectation(id="e", **kwargs)  # type: ignore[arg-type]
        result = evaluate_expectation(expectation, artifact)
        assert result is not None
        return result.passed

    assert check(field="inner.score", op=ExpectationOp.GE, value=0.5) is True
    assert check(field="inner.score", op=ExpectationOp.LT, value=0.5) is False
    assert check(field="inner.tags", op=ExpectationOp.CONTAINS, value="ok") is True
    assert (
        check(field="text", op=ExpectationOp.MATCHES, value=r"refund\s+policy") is True
    )
    assert check(field="text", op=ExpectationOp.IN, value=["other"]) is False
    assert check(field="inner", op=ExpectationOp.EXISTS) is True
    assert check(field="missing", op=ExpectationOp.NOT_EXISTS) is True
    assert check(field="missing", op=ExpectationOp.EXISTS) is False
    assert check(field="missing", op=ExpectationOp.EQ, value=1) is False

    other = Expectation(
        id="other-type",
        artifact_type="Other",
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    assert evaluate_expectation(other, artifact) is None


def test_block_expectation_fails_before_commit() -> None:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    flow = _payment_flow(expectation, ExpectationAction.BLOCK)
    app = flow.compile(validate=False)
    context = Context()
    context.create(Request(amount=-5), id="req:1")

    with pytest.raises(ExpectationViolation) as caught:
        app.run_context(context)

    error = caught.value
    assert error.expectation_id == "positive-amount"
    assert error.result.passed is False
    assert error.result.artifact_type == "Payment"
    assert error.result.expected == "0"
    assert error.result.actual == "-5.0"
    assert error.result.manifest_sha256
    assert error.to_dict()["result"]["expectation_id"] == "positive-amount"
    assert context.list_artifacts(Payment) == []
    assert context.latest(ExpectationManifest) is not None


def test_flag_expectation_records_result_and_receipt() -> None:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
        description="refunds are positive",
    )
    flow = _payment_flow(expectation, ExpectationAction.FLAG)
    result = flow.run(Request(amount=-5))

    payment_artifact = result.latest(Payment)
    assert payment_artifact is not None
    recorded = result.context.list_artifacts(ExpectationResult)
    assert len(recorded) == 1
    outcome = recorded[0].data
    assert outcome.expectation_id == "positive-amount"
    assert outcome.artifact_id == payment_artifact.id
    assert outcome.passed is False
    assert outcome.message
    assert outcome.manifest_sha256 == flow.expectation_manifest().manifest_sha256

    report = build_report(result.context, payment_artifact)
    assert len(report.expectation_manifests) == 1
    assert report.expectation_manifests[0].manifest_sha256 == outcome.manifest_sha256
    assert len(report.expectation_results) == 1
    assert report.expectation_results[0].expectation_id == "positive-amount"
    rendered = report_to_markdown(report)
    assert "## Expectations" in rendered
    assert "positive-amount" in rendered
    assert "### Expectation results" in rendered


def test_chat_seeds_expectation_manifest_into_session_context() -> None:
    from reactifact import SessionStore
    from reactifact.checkpoints import InMemoryKVBackend

    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    flow = _payment_flow(expectation, ExpectationAction.FLAG)
    chat = flow.compile(validate=False).chat(
        store=SessionStore(InMemoryKVBackend()),
        seed_factory=lambda _text, _session_id, _request: Request(amount=10),
        memory=None,
    )

    async def scenario() -> None:
        await chat.invoke("hello", session_id="s1")
        view = await chat.session("s1")
        manifest = view.context.latest(ExpectationManifest)
        assert manifest is not None
        assert (
            manifest.data.manifest_sha256 == flow.expectation_manifest().manifest_sha256
        )

    asyncio.run(scenario())


def test_passing_expectation_creates_no_result_artifact() -> None:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GE,
        value=0,
    )
    result = _payment_flow(expectation, ExpectationAction.FLAG).run(Request(amount=10))
    assert result.latest(Payment) is not None
    assert result.context.list_artifacts(ExpectationResult) == []
    assert result.context.latest(ExpectationManifest) is not None
