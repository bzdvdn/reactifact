"""Typed artifact expectations: pre-registered manifest, block and flag modes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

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


class Receipt(BaseModel):
    amount: float


def _flag_consumer_flow(
    *,
    acknowledge: bool = False,
    expectation: Expectation | None = None,
    waiver_policy: object | None = None,
) -> Flow:
    expectation = expectation or Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    flow = Flow("payments", waiver_policy=waiver_policy)  # type: ignore[arg-type]
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    pay_node = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=ExpectationAction.FLAG,
    )

    if acknowledge:

        def receive_ack(payment: Payment, flagged: list[ExpectationResult]) -> Receipt:
            return Receipt(amount=payment.amount)

        receive_node = flow.node(
            receive_ack,
            inputs={"payment": pay_node},
            name="receive",
        )
    else:

        def receive_plain(payment: Payment) -> Receipt:
            return Receipt(amount=payment.amount)

        receive_node = flow.node(
            receive_plain, inputs={"payment": pay_node}, name="receive"
        )
    flow.output(receive_node)
    return flow


def test_consumer_of_flag_expectation_is_unwaived_without_expectation_result() -> None:
    report = _flag_consumer_flow().validate()
    issues = [issue for issue in report.issues if issue.code == "unwaived"]
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert issues[0].artifact == "Payment"
    assert "positive-amount" in issues[0].message
    assert "ExpectationResult" in issues[0].message

    acknowledged = _flag_consumer_flow(acknowledge=True).validate()
    assert not any(issue.code == "unwaived" for issue in acknowledged.issues)


def test_waiver_suppresses_consumer_gate_and_is_visible_in_describe() -> None:
    from datetime import timedelta

    from reactifact.expectations import ExpectationWaiver

    future = datetime.now(UTC) + timedelta(days=1)
    flow = _flag_consumer_flow()
    waiver = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="legacy reply path is audited downstream",
        actor="team:payments",
        expires_at=future,
    )
    assert flow.expectation_waivers() == (waiver,)
    assert waiver.status() == "active"
    report = flow.validate()
    assert not any(
        issue.code in {"unwaived", "waiver_expired"} for issue in report.issues
    )
    assert report.waivers and report.waivers[0]["id"] == waiver.id
    assert report.waivers[0]["status"] == "active"
    assert "WAIVED  waiver:positive-amount:receive:1" in report.render()

    contract = flow.describe()
    assert contract.expectation_waivers == (waiver,)
    payload = contract.to_dict()
    assert payload["expectation_waivers"][0]["id"] == waiver.id
    assert "Expectation waivers" in contract.to_markdown()
    assert waiver.id in contract.to_markdown()

    # A waiver requires an explicit expiry or explicit indefinite=True.
    with pytest.raises(ValueError, match="expires_at or explicit indefinite"):
        ExpectationWaiver(
            id="bad",
            expectation_id="positive-amount",
            consumer="receive",
            reason="missing expiry",
            actor="team:payments",
        )
    with pytest.raises(ValueError, match="indefinite waiver"):
        ExpectationWaiver(
            id="bad",
            expectation_id="positive-amount",
            consumer="receive",
            reason="both",
            actor="team:payments",
            indefinite=True,
            expires_at=future,
        )


def test_expired_waiver_re_enables_gate_with_distinct_diagnostic() -> None:
    from datetime import timedelta

    flow = _flag_consumer_flow()
    past = datetime.now(UTC) - timedelta(days=1)
    first = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="temporary migration",
        actor="team:payments",
        expires_at=past,
    )
    report = flow.validate()
    expired = [issue for issue in report.issues if issue.code == "waiver_expired"]
    assert len(expired) == 1
    assert expired[0].severity == "warning"
    assert not any(issue.code == "unwaived" for issue in report.issues)
    assert report.waivers[0]["status"] == "expired"

    renewed = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="renewed migration window",
        actor="team:payments",
        indefinite=True,
        renewed_from=first.id,
    )
    assert len(flow.expectation_waivers()) == 2
    assert renewed.renewed_from == first.id
    assert renewed.id != first.id
    report = flow.validate()
    assert not any(
        issue.code in {"unwaived", "waiver_expired"} for issue in report.issues
    )


def test_expectation_consumer_gate_severity_and_warn_until_promotion() -> None:
    from datetime import timedelta

    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
        severity="error",
    )
    flow = Flow("payments")
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    pay_node = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=ExpectationAction.FLAG,
    )

    def receive(payment: Payment) -> Receipt:
        return Receipt(amount=payment.amount)

    receive_node = flow.node(receive, inputs={"payment": pay_node}, name="receive")
    flow.output(receive_node)
    issues = [issue for issue in flow.validate().issues if issue.code == "unwaived"]
    assert issues and issues[0].severity == "error"

    past = datetime.now(UTC) - timedelta(minutes=1)
    promoted = expectation.model_copy(
        update={"severity": "warning", "warn_until": past}
    )
    assert promoted.effective_severity() == "error"
    future = datetime.now(UTC) + timedelta(days=1)
    pending = expectation.model_copy(
        update={"severity": "warning", "warn_until": future}
    )
    assert pending.effective_severity() == "warning"


class Grade(BaseModel):
    value: float


class BooleanGrade(BaseModel):
    value: bool


class Verdict(BaseModel):
    ok: bool


def test_aggregate_expectation_reduces_across_artifacts_and_blocks_precommit() -> None:
    from reactifact import AggregateExpectation, AggregateOp
    from reactifact.expectations import evaluate_aggregate_expectation
    from reactifact.guardrails import ExpectationGuardrail, GuardrailPolicy

    expectation = AggregateExpectation(
        id="grades-complete",
        artifact_type=Grade,
        field="value",
        aggregate=AggregateOp.COUNT,
        op=ExpectationOp.GE,
        value=2,
    )
    assert expectation.aggregate is AggregateOp.COUNT

    grades = [Grade(value=1.0), Grade(value=3.0)]
    passed = evaluate_aggregate_expectation(expectation, grades)
    assert passed.passed and passed.aggregate == "count" and passed.actual == "2"
    assert not evaluate_aggregate_expectation(expectation, grades[:1]).passed

    mean = AggregateExpectation(
        id="grades-mean",
        artifact_type=Grade,
        field="value",
        aggregate=AggregateOp.MEAN,
        op=ExpectationOp.GE,
        value=2.0,
    )
    assert evaluate_aggregate_expectation(mean, grades).passed
    all_positive = AggregateExpectation(
        id="grades-all",
        artifact_type=BooleanGrade,
        field="value",
        aggregate=AggregateOp.ALL,
        op=ExpectationOp.EQ,
        value=True,
    )
    assert evaluate_aggregate_expectation(
        all_positive, [BooleanGrade(value=True), BooleanGrade(value=True)]
    ).passed
    assert not evaluate_aggregate_expectation(
        all_positive, [BooleanGrade(value=True), BooleanGrade(value=False)]
    ).passed

    flow = Flow("aggregate")
    request = flow.input(Request)

    def verdict(req: Request) -> Verdict:
        return Verdict(ok=req.amount > 0)

    node = flow.node(
        verdict,
        inputs={"req": request},
        name="verdict",
        aggregate_expectations=[expectation],
        on_expectation_violation=ExpectationAction.BLOCK,
    )
    flow.output(node)
    app = flow.compile(validate=False)
    context = Context()
    context.create(Request(amount=1), id="req:1")
    context.create(Grade(value=1), id="grade:1")
    with pytest.raises(ExpectationViolation):
        app.run_context(context)
    assert context.latest(Verdict) is None
    context.create(Grade(value=2), id="grade:2")
    result = app.run_context(context)
    assert result.latest(Verdict) is not None

    policy = GuardrailPolicy([ExpectationGuardrail(expectation)], on_violation="block")
    decision = policy.evaluate(Grade(value=1), Context())
    assert decision.action == "block"
    assert "count" in decision.reason or "expected" in decision.reason
    assert policy.evaluate(Grade(value=1), Context()).guardrail == "expectation"


def test_aggregate_flag_records_result_and_manifest() -> None:
    from reactifact import AggregateExpectation, AggregateOp

    expectation = AggregateExpectation(
        id="at-least-two",
        artifact_type=Grade,
        aggregate=AggregateOp.COUNT,
        op=ExpectationOp.GE,
        value=2,
    )
    flow = Flow("aggregate-flag")
    request = flow.input(Request)

    def verdict(req: Request) -> Verdict:
        return Verdict(ok=req.amount > 0)

    node = flow.node(
        verdict,
        inputs={"req": request},
        name="verdict",
        aggregate_expectations=[expectation],
        on_expectation_violation=ExpectationAction.FLAG,
    )
    flow.output(node)
    context = Context()
    context.create(Request(amount=1), id="req:1")
    context.create(Grade(value=1), id="grade:1")
    result = flow.compile(validate=False).run_context(context)
    assert result.latest(Verdict) is not None
    recorded = result.context.list_artifacts(ExpectationResult)
    assert len(recorded) == 1
    assert recorded[0].data.aggregate == "count"
    assert recorded[0].data.passed is False
    manifest = flow.expectation_manifest()
    assert manifest.aggregates == [expectation]
    assert recorded[0].data.manifest_sha256 == manifest.manifest_sha256
    # Manifests without aggregates keep the pre-aggregate shape and digest,
    # and legacy name-only expectations keep the 0.46 digest (new default
    # fields are omitted from the digest payload when empty/default).
    plain = Expectation(
        id="plain",
        artifact_type="Payment",
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    plain_manifest = build_expectation_manifest([plain])
    from reactifact.hashing import content_hash

    baseline_payload = {
        "schema_version": 1,
        "expectations": [
            {
                "id": "plain",
                "description": "",
                "artifact_type": "Payment",
                "field": "amount",
                "op": "gt",
                "value": 0,
                "message": "",
            }
        ],
    }
    assert plain_manifest.manifest_sha256 == content_hash(
        baseline_payload, domain="reactifact-expectations-v1"
    )
    with_id = build_expectation_manifest(
        [plain.model_copy(update={"artifact_type_id": "billing.Payment"})]
    )
    assert with_id.manifest_sha256 != plain_manifest.manifest_sha256


def test_artifact_type_accepts_model_class_with_canonical_type_id() -> None:
    from pydantic import ValidationError
    from reactifact.types import type_id_of

    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    assert expectation.artifact_type == "Payment"
    assert expectation.artifact_type_id == type_id_of(Payment)
    assert type(expectation.artifact_type) is str
    assert Expectation.model_json_schema()["properties"]["artifact_type"]["type"] == (
        "string"
    )

    payment = Artifact(Payment(amount=5), id="payment:1")
    result = evaluate_expectation(expectation, payment)
    assert result is not None and result.passed
    assert result.artifact_type == "Payment"
    assert result.artifact_type_id == type_id_of(Payment)

    legacy = Expectation(
        id="legacy",
        artifact_type="Payment",
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    assert legacy.artifact_type_id == ""
    assert evaluate_expectation(legacy, payment).passed  # type: ignore[union-attr]
    assert expectation.config_digest() != legacy.config_digest()

    with pytest.raises(ValidationError, match="BaseModel subclass"):
        Expectation(id="bad", artifact_type=int)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="conflicts with the canonical"):
        Expectation(
            id="bad-id",
            artifact_type=Payment,
            artifact_type_id="other.Payment",
        )
    with pytest.raises(ValidationError, match="requires a non-empty artifact_type"):
        Expectation(
            id="id-only",
            artifact_type_id=type_id_of(Payment),
            op=ExpectationOp.EQ,
        )
    same = Expectation(
        id="same-id",
        artifact_type=Payment,
        artifact_type_id=type_id_of(Payment),
        op=ExpectationOp.EQ,
    )
    assert same.artifact_type_id == type_id_of(Payment)


def test_artifact_type_id_disambiguates_same_name_and_resolves_aliases() -> None:
    from pydantic import BaseModel as PydanticBaseModel
    from reactifact import AggregateExpectation, AggregateOp
    from reactifact.types import register, type_id_of

    SameA = type(
        "Same",
        (PydanticBaseModel,),
        {"__annotations__": {"value": int}},
    )
    SameB = type(
        "Same",
        (PydanticBaseModel,),
        {"__annotations__": {"value": int}},
    )
    register(SameA, type_id="test.same.a")
    register(SameB, type_id="test.same.b")
    expectation_a = Expectation(
        id="same-a",
        artifact_type=SameA,
        field="value",
        op=ExpectationOp.GT,
        value=0,
    )
    data_a = SameA(value=1)
    data_b = SameB(value=1)
    assert type(data_a).__name__ == type(data_b).__name__ == "Same"
    assert expectation_a.artifact_type_id == type_id_of(SameA)
    assert evaluate_expectation(expectation_a, data_a).passed  # type: ignore[union-attr]
    assert evaluate_expectation(expectation_a, data_b) is None
    # A legacy name-only expectation still matches both classes by name.
    legacy = Expectation(
        id="same-legacy",
        artifact_type="Same",
        field="value",
        op=ExpectationOp.GT,
        value=0,
    )
    assert evaluate_expectation(legacy, data_a) is not None
    assert evaluate_expectation(legacy, data_b) is not None

    class AliasedPayment(PydanticBaseModel):
        amount: float

    register(
        AliasedPayment,
        type_id="test.aliased.v1",
        aliases=["legacy.aliased"],
    )
    by_alias = Expectation(
        id="aliased",
        artifact_type="AliasedPayment",
        artifact_type_id="legacy.aliased",
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    aliased_result = evaluate_expectation(by_alias, AliasedPayment(amount=3))
    assert aliased_result is not None and aliased_result.passed
    assert aliased_result.artifact_type_id == "test.aliased.v1"

    aggregate = AggregateExpectation(
        id="same-a-count",
        artifact_type=SameA,
        aggregate=AggregateOp.COUNT,
        op=ExpectationOp.EQ,
        value=2,
    )
    assert aggregate.artifact_type_id == type_id_of(SameA)
    from reactifact.expectations import evaluate_aggregate_expectation

    aggregated = evaluate_aggregate_expectation(
        aggregate, [data_a, data_b, SameA(value=2)]
    )
    assert aggregated.passed and aggregated.artifact_type_id == type_id_of(SameA)


def test_describe_surfaces_canonical_artifact_type_id() -> None:
    from reactifact.types import type_id_of

    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    flow = _flag_consumer_flow(expectation=expectation)
    contract = flow.describe()
    row = next(item for item in contract.expectations if item.id == "positive-amount")
    assert row.artifact_type == "Payment"
    assert row.artifact_type_id == type_id_of(Payment)
    assert contract.to_dict()["expectations"][0]["artifact_type_id"] == type_id_of(
        Payment
    )
    assert "## Expectations" in contract.to_markdown()
    assert type_id_of(Payment) in contract.to_markdown()


def test_versioned_expectation_registry_and_manifest() -> None:
    from reactifact import ExpectationRegistry

    registry = ExpectationRegistry()
    v1 = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    v2 = v1.model_copy(update={"value": 1})
    registry.register(v1, version="1")
    registry.register(v2, version="2")
    assert registry.versions("positive-amount") == ("1", "2")
    assert registry.get("positive-amount", version="2") == v2
    with pytest.raises(ValueError, match="already registered"):
        registry.register(v2, version="2")
    with pytest.raises(KeyError):
        registry.get("positive-amount", version="9")
    manifest = registry.manifest([("positive-amount", "2")])
    assert manifest.expectations == [v2]
    assert registry.definitions() == {"positive-amount": ("1", "2")}
    with pytest.raises(ValueError, match="non-empty"):
        registry.register(v1, version=" ")
    assert registry.manifest(["positive-amount"]).expectations == [v1]


def _quarantine_flow(policy: str = "ignore") -> Flow:
    expectation = Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
    )
    flow = Flow("quarantine")
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    def ship(payment: Payment) -> Receipt:
        return Receipt(amount=payment.amount)

    pay_node = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=ExpectationAction.QUARANTINE,
    )
    ship_node = flow.node(
        ship,
        inputs={"payment": pay_node},
        name="ship",
        quarantine_policy=policy,  # type: ignore[arg-type]
    )
    flow.output(ship_node)
    return flow


def test_quarantine_marks_committed_artifact_and_never_retroactively_undoes() -> None:
    from reactifact import (
        QuarantineMarker,
        is_quarantined,
        quarantine_markers,
        record_quarantine_compensation,
    )

    result = _quarantine_flow().run(Request(amount=-5))
    payment = result.latest(Payment)
    assert payment is not None  # quarantine does not undo the commit
    assert result.latest(Receipt) is not None  # ignore policy keeps behavior
    markers = quarantine_markers(result.context, payment.id)
    assert len(markers) == 1
    marker = markers[0].data
    assert isinstance(marker, QuarantineMarker)
    assert marker.expectation_id == "positive-amount"
    assert marker.artifact_id == payment.id
    assert marker.aggregate == ""
    assert is_quarantined(result.context, payment.id)
    assert not is_quarantined(result.context, "missing")

    compensation = record_quarantine_compensation(
        result.context,
        markers[0].id,
        actor="team:ops",
        reason="external ledger corrected manually",
        note="no retroactive undo",
    )
    assert compensation.data.marker_id == markers[0].id
    assert compensation.data.actor == "team:ops"
    with pytest.raises(ValueError, match="unknown quarantine marker"):
        record_quarantine_compensation(result.context, "missing", actor="a", reason="r")


def test_quarantine_consumer_opt_in_skip_and_propagate() -> None:
    from reactifact import quarantine_markers

    skipped = _quarantine_flow("skip").run(Request(amount=-5))
    assert skipped.latest(Payment) is not None
    assert skipped.latest(Receipt) is None
    assert quarantine_markers(skipped.context)

    propagated = _quarantine_flow("propagate").run(Request(amount=-5))
    receipt = propagated.latest(Receipt)
    assert receipt is not None
    markers = quarantine_markers(propagated.context, receipt.id)
    assert len(markers) == 1
    assert markers[0].data.propagated_from
    assert markers[0].data.artifact_type == "Receipt"
    # Passing expectations do not mark anything.
    clean = _quarantine_flow("skip").run(Request(amount=10))
    assert clean.latest(Receipt) is not None
    assert not quarantine_markers(clean.context)


def _promoted_expectation(
    *,
    warn_until: datetime,
    owner: str = "team:payments",
    severity: str = "warning",
) -> Expectation:
    return Expectation(
        id="positive-amount",
        artifact_type=Payment,
        field="amount",
        op=ExpectationOp.GT,
        value=0,
        warn_until=warn_until,
        owner=owner,
        severity=severity,  # type: ignore[arg-type]
    )


def test_stage_promotion_issue_appears_without_violations_and_stays_warning_notice() -> (
    None
):
    from datetime import timedelta

    past = datetime.now(UTC) - timedelta(minutes=1)
    expectation = _promoted_expectation(warn_until=past, owner="team:payments")
    flow = Flow("promotion")
    request = flow.input(Request)

    def pay(req: Request) -> Payment:
        return Payment(amount=req.amount)

    node = flow.node(
        pay,
        inputs={"req": request},
        name="pay",
        expectations=[expectation],
        on_expectation_violation=ExpectationAction.FLAG,
    )
    flow.output(node)
    report = flow.validate()
    issues = [
        issue for issue in report.issues if issue.code == "expectation_stage_promoted"
    ]
    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "warning"
    assert issue.detail["expectation_id"] == "positive-amount"
    assert issue.detail["old_stage"] == "warning"
    assert issue.detail["new_stage"] == "error"
    assert issue.detail["effective_stage"] == "error"
    assert issue.detail["owner"] == "team:payments"
    assert issue.detail["warn_until"] == past.isoformat()
    assert issue.detail["acknowledged"] == "missing"
    assert issue.detail["config_sha256"] == expectation.config_digest()
    assert "auto-promoted from warning to error" in issue.message
    assert "expectation_stage_promoted" in report.render()

    future = datetime.now(UTC) + timedelta(days=1)
    assert not _promoted_expectation(warn_until=future).is_promoted()
    assert not _promoted_expectation(warn_until=past, severity="error").is_promoted()
    future_flow = _flag_consumer_flow(
        expectation=_promoted_expectation(warn_until=future)
    )
    assert not any(
        issue.code == "expectation_stage_promoted"
        for issue in future_flow.validate().issues
    )


def test_stage_ack_suppresses_only_notice_not_gate_and_is_scoped_by_config() -> None:
    from datetime import timedelta

    from reactifact.expectations import stage_ack_matches

    past = datetime.now(UTC) - timedelta(minutes=1)
    future = datetime.now(UTC) + timedelta(days=1)
    now = datetime.now(UTC)
    expectation = _promoted_expectation(warn_until=past, owner="team:payments")
    flow = _flag_consumer_flow(expectation=expectation)
    ack = flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="team:payments",
        reason="promotion reviewed; gate stays error",
        expires_at=future,
        acknowledged_at=now,
    )
    assert flow.expectation_stage_acks() == (ack,)
    assert ack.config_sha256 == expectation.config_digest()
    assert ack.status(now=now) == "active"

    report = flow.validate()
    assert not any(
        issue.code == "expectation_stage_promoted" for issue in report.issues
    )
    # The gate is unchanged: the unwaived consumer is still an error.
    unwaived = [issue for issue in report.issues if issue.code == "unwaived"]
    assert unwaived and unwaived[0].severity == "error"
    assert report.stage_acks[0]["id"] == ack.id
    assert report.stage_acks[0]["status"] == "active"
    assert f"ACK     {ack.id} (active)" in report.render()

    contract = flow.describe()
    row = next(item for item in contract.expectations if item.id == "positive-amount")
    assert row.effective_severity == "error"
    assert row.promoted is True
    assert row.acknowledged is True
    assert row.owner == "team:payments"
    assert row.warn_until == past.isoformat()
    assert contract.expectation_stage_acks == (ack,)
    payload = contract.to_dict()
    assert payload["expectations"][0]["acknowledged"] is True
    assert payload["expectation_stage_acks"][0]["id"] == ack.id
    rendered = contract.to_markdown()
    assert "## Expectations" in rendered
    assert "promotion acknowledged" in rendered
    assert "## Expectation stage acknowledgments" in rendered

    # Changing any expectation definition (or its deadline) invalidates the ack.
    changed_owner = expectation.model_copy(update={"owner": "other-team"})
    changed_deadline = expectation.model_copy(update={"warn_until": today_past()})
    assert not stage_ack_matches(ack, changed_owner)
    assert not stage_ack_matches(ack, changed_deadline)


def today_past() -> datetime:
    from datetime import timedelta

    return datetime.now(UTC) - timedelta(hours=1)


def test_expired_stage_ack_resurfaces_notice_and_renewal_appends() -> None:
    from datetime import timedelta

    now = datetime.now(UTC)
    past = now - timedelta(days=1)
    flow = _flag_consumer_flow(expectation=_promoted_expectation(warn_until=past))
    expired = flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="team:payments",
        reason="temporary acknowledgment",
        expires_at=now - timedelta(minutes=1),
        acknowledged_at=now - timedelta(days=1),
    )
    report = flow.validate()
    issues = [
        issue for issue in report.issues if issue.code == "expectation_stage_promoted"
    ]
    assert len(issues) == 1
    assert issues[0].detail["acknowledged"] == "expired"
    assert issues[0].detail["ack_id"] == expired.id
    assert "expired" in issues[0].message
    assert report.stage_acks[0]["status"] == "expired"

    renewed = flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="team:payments",
        reason="renewed window after review",
        indefinite=True,
        acknowledged_at=now,
        renewed_from=expired.id,
    )
    assert len(flow.expectation_stage_acks()) == 2
    assert renewed.renewed_from == expired.id
    assert renewed.id != expired.id
    report = flow.validate()
    assert not any(
        issue.code == "expectation_stage_promoted" for issue in report.issues
    )
    assert {item["status"] for item in report.stage_acks} == {"active", "expired"}


def test_stage_ack_summary_is_derived_consistently_in_validation_and_contracts() -> (
    None
):
    from datetime import timedelta

    now = datetime.now(UTC)
    past = now - timedelta(days=1)
    future = now + timedelta(days=1)
    flow = _flag_consumer_flow(expectation=_promoted_expectation(warn_until=past))
    flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="alice",
        reason="active expiring ack",
        expires_at=future,
        acknowledged_at=now,
        id="ack-expiring",
    )
    flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="alice",
        reason="expired ack",
        expires_at=past,
        acknowledged_at=now - timedelta(days=2),
        id="ack-expired",
    )
    flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="alice",
        reason="permanent ack",
        indefinite=True,
        acknowledged_at=now,
        id="ack-indefinite",
    )

    summary = {
        "total": 3,
        "active": 2,
        "expired": 1,
        "indefinite": 1,
        "active_expiring": 1,
    }
    report = flow.validate()
    validation_payload = report.to_dict()
    assert validation_payload["stage_ack_summary"] == summary
    assert summary["active"] == summary["indefinite"] + summary["active_expiring"]
    assert summary["total"] == summary["active"] + summary["expired"]

    contract = flow.describe()
    contract_payload = contract.to_dict()
    assert contract_payload["expectation_stage_ack_summary"] == summary
    rendered = contract.to_html()
    assert "2</b> active acks" in rendered
    assert "1</b> indefinite acks" in rendered
    assert "1</b> expiring acks" in rendered
    assert "1</b> expired acks" in rendered
    assert (
        "3 recorded: 2 active (1 indefinite, 1 expiring), 1 expired."
        in contract.to_markdown()
    )


def test_waiver_policy_warns_on_repeated_self_renewals_and_actor_resets():
    from datetime import timedelta

    from reactifact import ExpectationWaiverPolicy

    future = datetime.now(UTC) + timedelta(days=2)
    flow = _flag_consumer_flow(
        waiver_policy=ExpectationWaiverPolicy(
            max_self_renewals=2,
            require_distinct_after=None,
        )
    )
    first = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="initial",
        actor="alice",
        expires_at=future,
    )
    second = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="renew 1",
        actor="alice",
        expires_at=future,
        renewed_from=first.id,
    )
    third = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="renew 2",
        actor="alice",
        expires_at=future,
        renewed_from=second.id,
    )
    report = flow.validate()
    warnings = [
        issue for issue in report.issues if issue.code == "waiver_self_renewal_repeated"
    ]
    assert len(warnings) == 1
    assert warnings[0].severity == "warning"
    assert warnings[0].detail["self_renewals"] == "2"
    assert warnings[0].detail["threshold"] == "2"
    assert warnings[0].detail["actor"] == "alice"
    assert [entry["self_renewal_streak"] for entry in report.waivers] == [0, 1, 2]
    assert [entry["repeated"] for entry in report.waivers] == [False, False, True]
    assert not any(
        error.code == "waiver_distinct_approver_required" for error in report.issues
    )

    # A different actor resets the consecutive self-renewal streak.
    fourth = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="distinct reviewer",
        actor="bob",
        expires_at=future,
        renewed_from=third.id,
    )
    report = flow.validate()
    assert not any(
        issue.code == "waiver_self_renewal_repeated" for issue in report.issues
    )
    assert report.waivers[-1]["self_renewal_streak"] == 0
    assert report.waivers[-1]["actor"] == "bob"
    assert fourth.renewed_from == third.id
    contract = flow.describe()
    assert contract.waiver_policy is not None
    assert contract.waiver_policy.max_self_renewals == 2
    assert contract.waiver_policy.require_distinct_after is None
    assert contract.to_dict()["waiver_policy"] == {
        "max_self_renewals": 2,
        "require_distinct_after": None,
    }


def test_waiver_policy_rejects_self_renewal_past_distinct_threshold():
    from datetime import timedelta

    from reactifact import (
        WAIVER_DISTINCT_APPROVER_REQUIRED,
        ExpectationWaiverPolicy,
        WaiverPolicyViolation,
    )

    future = datetime.now(UTC) + timedelta(days=2)
    flow = _flag_consumer_flow(
        waiver_policy=ExpectationWaiverPolicy(
            max_self_renewals=1,
            require_distinct_after=1,
        )
    )
    first = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="initial",
        actor="alice",
        expires_at=future,
    )
    second = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="self renewal allowed at threshold",
        actor="alice",
        expires_at=future,
        renewed_from=first.id,
    )
    report = flow.validate()
    assert any(
        issue.code == "waiver_self_renewal_repeated" and issue.severity == "warning"
        for issue in report.issues
    )
    assert report.waivers[-1]["requires_distinct_approver"] is True
    assert report.waivers[-1]["policy_violation"] is False

    with pytest.raises(WaiverPolicyViolation) as caught:
        flow.waive_expectation(
            "positive-amount",
            "receive",
            reason="same actor past threshold",
            actor="alice",
            expires_at=future,
            renewed_from=second.id,
        )
    error = caught.value
    assert error.reason_code == WAIVER_DISTINCT_APPROVER_REQUIRED
    assert error.code == WAIVER_DISTINCT_APPROVER_REQUIRED
    assert error.expectation_id == "positive-amount"
    assert error.consumer == "receive"
    assert error.actor == "alice"
    assert error.self_renewals == 2
    assert error.threshold == 1
    assert error.to_dict()["code"] == WAIVER_DISTINCT_APPROVER_REQUIRED
    assert len(flow.expectation_waivers()) == 2

    distinct = flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="second pair of eyes",
        actor="bob",
        expires_at=future,
        renewed_from=second.id,
    )
    assert distinct.actor == "bob"
    assert flow.validate().waivers[-1]["self_renewal_streak"] == 0


def test_validation_reports_policy_violation_for_constructed_waiver_chain():
    from datetime import timedelta

    from reactifact import (
        WAIVER_DISTINCT_APPROVER_REQUIRED,
        ExpectationWaiver,
        ExpectationWaiverPolicy,
    )
    from reactifact.validate import validate_contracts

    future = datetime.now(UTC) + timedelta(days=2)
    waivers = [
        ExpectationWaiver(
            id=f"w{i}",
            expectation_id="positive-amount",
            consumer="receive",
            reason="r",
            actor="alice",
            expires_at=future,
            renewed_from="" if i == 0 else f"w{i - 1}",
        )
        for i in range(3)
    ]
    report = validate_contracts(
        groups=[],
        expectation_waivers=waivers,
        waiver_policy=ExpectationWaiverPolicy(
            max_self_renewals=1,
            require_distinct_after=1,
        ),
    )
    errors = [
        issue
        for issue in report.issues
        if issue.code == WAIVER_DISTINCT_APPROVER_REQUIRED
    ]
    assert len(errors) == 1
    assert errors[0].severity == "error"
    assert errors[0].detail["self_renewals"] == "2"
    assert errors[0].detail["threshold"] == "1"


def test_stage_ack_validation_and_aggregate_promotion() -> None:
    from datetime import timedelta

    from reactifact import AggregateExpectation, AggregateOp, ExpectationStageAck

    past = datetime.now(UTC) - timedelta(minutes=1)
    future = datetime.now(UTC) + timedelta(days=1)
    flow = _flag_consumer_flow(expectation=_promoted_expectation(warn_until=past))
    with pytest.raises(ValueError, match="unknown expectation"):
        flow.acknowledge_stage_promotion(
            "missing", actor="a", reason="r", indefinite=True
        )
    with pytest.raises(ValueError, match="no warning stage"):
        const_flow = _flag_consumer_flow()
        const_flow.acknowledge_stage_promotion(
            "positive-amount", actor="a", reason="r", indefinite=True
        )
    with pytest.raises(ValueError, match="expires_at or explicit indefinite"):
        ExpectationStageAck(
            id="ack",
            expectation_id="positive-amount",
            config_sha256="x" * 64,
            warn_until=past,
            actor="a",
            reason="r",
            acknowledged_at=datetime.now(UTC),
        )
    with pytest.raises(ValueError, match="indefinite acknowledgment"):
        ExpectationStageAck(
            id="ack",
            expectation_id="positive-amount",
            config_sha256="x" * 64,
            warn_until=past,
            actor="a",
            reason="r",
            acknowledged_at=datetime.now(UTC),
            expires_at=future,
            indefinite=True,
        )
    first = flow.acknowledge_stage_promotion(
        "positive-amount",
        actor="a",
        reason="r",
        expires_at=future,
        id="ack:1",
    )
    with pytest.raises(ValueError, match="duplicate stage acknowledgment"):
        flow.acknowledge_stage_promotion(
            "positive-amount",
            actor="a",
            reason="r",
            expires_at=future,
            id=first.id,
        )

    aggregate = AggregateExpectation(
        id="grades-complete",
        artifact_type=Grade,
        field="value",
        aggregate=AggregateOp.COUNT,
        op=ExpectationOp.GE,
        value=1,
        warn_until=past,
        owner="team:grades",
    )
    agg_flow = Flow("aggregate-promotion")
    request = agg_flow.input(Request)

    def verdict(req: Request) -> Verdict:
        return Verdict(ok=req.amount > 0)

    node = agg_flow.node(
        verdict,
        inputs={"req": request},
        name="verdict",
        aggregate_expectations=[aggregate],
        on_expectation_violation=ExpectationAction.BLOCK,
    )
    agg_flow.output(node)
    promo = [
        issue
        for issue in agg_flow.validate().issues
        if issue.code == "expectation_stage_promoted"
    ]
    assert promo
    assert promo[0].detail["owner"] == "team:grades"
    assert promo[0].detail["expectation_id"] == "grades-complete"


def test_trace_records_waiver_decision_for_consumer_node() -> None:
    flow = _flag_consumer_flow()
    flow.waive_expectation(
        "positive-amount",
        "receive",
        reason="legacy reply path is audited downstream",
        actor="team:payments",
        indefinite=True,
    )
    result = flow.compile(traces=True).run(Request(amount=10))
    trace = asyncio.run(result.trace())
    assert trace is not None
    waived = [d for d in trace.decisions if d.code == "expectation_waived"]
    assert waived
    assert waived[0].agent == "receive"
    assert waived[0].detail["expectation_id"] == "positive-amount"
