"""Join ambiguity: static duplicate-type rejection, runtime fail-loud and opt-in policy."""

from __future__ import annotations

import pytest
from pydantic import BaseModel
from reactifact import (
    AmbiguousJoinError,
    Context,
    Flow,
    JoinCandidate,
    LatestBy,
    ReplayRecord,
    ReplayStateMismatch,
    RunConfig,
    record_replay_provenance,
    verify_replay_state,
)
from reactifact.audit import build_report, context_hash, report_to_markdown
from reactifact.consume import CorrelatedConsume, JoinConsume


class Request(BaseModel):
    order_id: str


class Item(BaseModel):
    order_id: str
    source: str = ""


class Label(BaseModel):
    order_id: str


class Merged(BaseModel):
    item_source: str
    label: str


class Decision(BaseModel):
    order_id: str
    source: str = ""


class Policy(BaseModel):
    order_id: str


class Note(BaseModel):
    text: str


def _ambiguous_flow(*, on_duplicate: object = "error") -> tuple[Flow, type]:
    flow = Flow("ambiguous")

    def left(req: Request) -> Item:
        return Item(order_id=req.order_id, source="left")

    def right(req: Request) -> Item:
        return Item(order_id=req.order_id, source="right")

    def label(req: Request) -> Label:
        return Label(order_id=req.order_id)

    def merge(item: Item, label: Label) -> Merged:
        return Merged(item_source=item.source, label=label.order_id)

    req = flow.input(Request)
    left_port = flow.node(left, inputs={"req": req}, name="left", provenance=None)
    flow.node(right, inputs={"req": req}, name="right", provenance=None)
    label_port = flow.node(label, inputs={"req": req}, name="label", provenance=None)
    joined_item, joined_label = flow.join(
        left_port.created,
        label_port.created,
        key=lambda data: data.order_id,
        on_duplicate=on_duplicate,  # type: ignore[arg-type]
    )
    merged = flow.node(
        merge,
        inputs={"item": joined_item, "label": joined_label},
        name="merge",
        provenance=None,
    )
    flow.output(merged)
    return flow, Merged


def test_flow_join_rejects_same_artifact_type_twice() -> None:
    flow = Flow("duplicate-join")
    a = flow.input(Item)
    b = flow.input(Item)
    with pytest.raises(TypeError, match="artifact type 'Item' more than once"):
        flow.join(a, b, key=lambda data: data.order_id)


def test_correlated_consume_rejects_duplicate_require_and_selector_validation() -> None:
    with pytest.raises(TypeError, match="duplicate types"):
        CorrelatedConsume(key=lambda d: d.order_id, require=(Decision, Decision))
    with pytest.raises(TypeError, match="duplicate types"):
        JoinConsume(Decision, Decision, key=lambda d: d.order_id)

    ctx = Context()
    ctx.create(Decision(order_id="o", source="a"), id="d1")
    ctx.create(Decision(order_id="o", source="b"), id="d2")
    ctx.create(Policy(order_id="o"), id="p1")

    consume = CorrelatedConsume(
        key=lambda d: d.order_id,
        require=(Decision, Policy),
        on_duplicate="error",
    )
    with pytest.raises(AmbiguousJoinError) as caught:
        consume.group_for(ctx, "o")
    assert caught.value.key == "o"
    assert caught.value.artifact_type == "Decision"
    assert set(caught.value.candidate_ids) == {"d1", "d2"}
    assert all(isinstance(item, JoinCandidate) for item in caught.value.candidates)
    assert all(
        item.version == 0 and item.content_hash for item in caught.value.candidates
    )

    latest = CorrelatedConsume(
        key=lambda d: d.order_id,
        require=(Decision, Policy),
        on_duplicate=LatestBy(lambda artifact: artifact.data.source),
    )
    assert latest.group_for(ctx, "o")[Decision].id == "d2"

    selector = CorrelatedConsume(
        key=lambda d: d.order_id,
        require=(Decision, Policy),
        on_duplicate=lambda key, candidates: candidates[0],
    )
    assert selector.group_for(ctx, "o")[Decision].id == "d1"

    invalid = CorrelatedConsume(
        key=lambda d: d.order_id,
        require=(Decision, Policy),
        on_duplicate=lambda key, candidates: "not-an-artifact",
    )
    with pytest.raises(TypeError, match="candidate artifacts"):
        invalid.group_for(ctx, "o")


def test_runtime_ambiguous_join_fails_loud_before_commit() -> None:
    flow, merged_type = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o1"), id="req:1")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)
    error = caught.value
    assert error.artifact_type == "Item"
    assert len(error.candidate_ids) == 2
    assert all(
        isinstance(item, JoinCandidate)
        and item.artifact_id in error.candidate_ids
        and item.artifact_type == "Item"
        and item.content_hash
        for item in error.candidates
    )
    assert error.agent == "merge"
    assert error.event_type in {"artifact_created", "artifact_updated"}
    assert error.event_artifact_id
    assert error.run_id
    assert error.generation >= 2
    assert error.context_version == context.version
    assert error.context_sha256 == context_hash(context)
    payload = error.to_dict()
    assert payload["error"] == "AmbiguousJoinError"
    assert payload["key"] == "o1"
    assert payload["candidates"][0]["artifact_id"] in error.candidate_ids
    assert payload["context_sha256"] == error.context_sha256
    assert payload["policy"] == "error"

    # isolate_errors=True records an agent error and consumes the generation;
    # it never parks a PendingQuestion.
    isolated = flow.compile(validate=False, config=RunConfig(isolate_errors=True)).run(
        Request(order_id="o2")
    )
    assert isolated.context.list_artifacts(merged_type) == []


def test_same_context_retry_with_selector_replays_from_pending_batch() -> None:
    flow, _ = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o4"), id="req:4")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)
    error = caught.value
    assert error.context_sha256 == context_hash(context)

    fixed, merged_type = _ambiguous_flow(
        on_duplicate=LatestBy(lambda artifact: artifact.data.source)
    )
    result = fixed.compile(validate=False).run_context(context)
    merged = result.context.latest(merged_type)
    assert merged is not None
    assert merged.data.item_source == "right"
    assert merged.data.label == "o4"
    # The pending batch from the aborted generation was replayed, not re-seeded.
    assert len(context.list_artifacts(Item)) == 2


def test_explicit_selector_policy_resolves_duplicate_join() -> None:
    flow, merged_type = _ambiguous_flow(
        on_duplicate=LatestBy(lambda artifact: artifact.data.source)
    )
    result = flow.run(Request(order_id="o3"), validate=False)
    merged = result.context.latest(merged_type)
    assert merged is not None
    assert merged.data.item_source == "right"
    assert merged.data.label == "o3"


def test_validate_warns_on_multiple_producers_for_joined_type() -> None:
    flow, _ = _ambiguous_flow()
    report = flow.validate()
    warnings = [
        issue for issue in report.issues if issue.code == "join_multiple_producers"
    ]
    assert warnings
    assert warnings[0].severity == "warning"
    assert warnings[0].artifact == "Item"
    assert "left" in warnings[0].message and "right" in warnings[0].message


def test_verify_replay_state_reports_candidate_drift() -> None:
    flow, _ = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o5"), id="req:5")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)
    error = caught.value

    clean = verify_replay_state(error, context)
    assert clean.hash_matches is True
    assert clean.candidates_changed is False
    assert clean.mode == "replay"
    assert clean.accepted is False

    first_id = error.candidates[0].artifact_id
    second_id = error.candidates[1].artifact_id
    context.update(first_id, Item(order_id="o5", source="changed"))
    context.delete(second_id)
    context.create(Item(order_id="o5", source="extra"), id="item:extra")

    with pytest.raises(ReplayStateMismatch) as mismatch:
        verify_replay_state(error, context)
    drift = mismatch.value.drift
    assert drift.hash_matches is False
    assert [item.artifact_id for item in drift.changed] == [first_id]
    assert drift.changed[0].recorded_version == 0
    assert drift.changed[0].current_version == 1
    assert drift.changed[0].recorded_hash != drift.changed[0].current_hash
    assert drift.missing == [second_id]
    assert [item.artifact_id for item in drift.added] == ["item:extra"]
    assert "changed=" in str(mismatch.value)
    assert drift.mode == "drift"
    assert drift.accepted is False
    payload = mismatch.value.to_dict()
    assert payload["error"] == "ReplayStateMismatch"
    assert payload["drift"]["changed"][0]["artifact_id"] == first_id
    with pytest.raises(ValueError, match="non-empty reason"):
        verify_replay_state(error, context, allow_drift=True)
    with pytest.raises(ValueError, match="unaccepted"):
        record_replay_provenance(context, drift)

    allowed = verify_replay_state(
        error,
        context,
        allow_drift=True,
        reason="candidate changed by ops",
        actor="alice",
    )
    assert allowed.hash_matches is False
    assert allowed.candidates_changed is True
    assert allowed.mode == "fresh_after_drift"
    assert allowed.accepted is True
    assert allowed.reason == "candidate changed by ops"
    assert allowed.actor == "alice"
    assert allowed.to_dict()["accepted"] is True


def test_record_clean_replay_provenance() -> None:
    flow, _ = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o7"), id="req:7")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)
    clean = verify_replay_state(caught.value, context)
    record = record_replay_provenance(context, clean)
    assert isinstance(record.data, ReplayRecord)
    assert record.data.drift.mode == "replay"
    assert record.data.drift.accepted is False
    assert record_replay_provenance(context, clean).id == record.id


def test_allowed_drift_is_recorded_in_run_provenance_and_receipt() -> None:
    flow, _ = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o8"), id="req:8")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)

    # Unrelated state moved: candidates still match, but context hash does not.
    context.create(Note(text="unrelated"), id="note:1")
    with pytest.raises(ReplayStateMismatch):
        verify_replay_state(caught.value, context)
    drift = verify_replay_state(
        caught.value,
        context,
        allow_drift=True,
        reason="unrelated note added before retry",
        actor="ops",
    )
    assert drift.candidates_changed is False
    assert drift.mode == "fresh_after_drift"
    record = record_replay_provenance(context, drift)
    assert isinstance(record.data, ReplayRecord)

    fixed, merged_type = _ambiguous_flow(
        on_duplicate=LatestBy(lambda artifact: artifact.data.source)
    )
    result = fixed.compile(validate=False).run_context(context)
    merged = result.context.latest(merged_type)
    assert merged is not None
    assert merged.data.item_source == "right"

    report = build_report(context, merged)
    assert len(report.replays) == 1
    recorded = report.replays[0].drift
    assert recorded.mode == "fresh_after_drift"
    assert recorded.accepted is True
    assert recorded.reason == "unrelated note added before retry"
    assert recorded.actor == "ops"
    assert recorded.expected_sha256 == caught.value.context_sha256
    rendered = report_to_markdown(report)
    assert "## Replay provenance" in rendered
    assert "fresh_after_drift" in rendered
    assert "unrelated note added before retry" in rendered
    assert "| fresh_after_drift | yes |" in rendered


def test_replay_reason_code_is_write_strict_and_accepts_registered_code() -> None:
    from reactifact import (
        classify_replay_reason_code,
        deprecate_replay_reason_code,
        register_replay_reason_code,
    )

    code = "app.join_test.accepted_after_review"
    replacement = "app.join_test.accepted_by_operator"
    register_replay_reason_code(code, description="review accepted")
    register_replay_reason_code(replacement, description="operator accepted")

    flow, _ = _ambiguous_flow()
    context = Context()
    context.create(Request(order_id="o9"), id="req:9")
    with pytest.raises(AmbiguousJoinError) as caught:
        flow.compile(validate=False).run_context(context)
    context.create(Note(text="moved before retry"), id="note:9")

    with pytest.raises(ValueError, match="namespaced"):
        verify_replay_state(
            caught.value,
            context,
            allow_drift=True,
            reason="ops",
            reason_code="not a namespaced code",
        )
    with pytest.raises(ValueError, match="unknown reason code"):
        verify_replay_state(
            caught.value,
            context,
            allow_drift=True,
            reason="ops",
            reason_code="app.join_test.unregistered",
        )

    drift = verify_replay_state(
        caught.value,
        context,
        allow_drift=True,
        reason="candidate changed by ops",
        actor="ops",
        reason_code=code,
    )
    assert drift.reason_code == code
    assert drift.reason_code_status == "active"
    assert classify_replay_reason_code(code) == "active"
    assert drift.to_dict()["reason_code_status"] == "active"
    record = record_replay_provenance(context, drift)
    assert record.data.drift.reason_code == code

    future = drift.model_copy(update={"reason_code": "app.join_test.future_v9"})
    assert future.reason_code_status == "unclassified"
    future_record = record_replay_provenance(
        context, future, artifact_id="replay:future"
    )
    assert future_record.data.drift.reason_code == "app.join_test.future_v9"
    report = build_report(context, context.get("req:9"))
    assert sorted(record.drift.reason_code for record in report.replays) == [
        "app.join_test.accepted_after_review",
        "app.join_test.future_v9",
    ]
    rendered = report_to_markdown(report)
    assert "app.join_test.accepted_after_review" in rendered
    assert "app.join_test.future_v9 (unclassified)" in rendered

    deprecate_replay_reason_code(code, since="0.47", replaced_by=replacement)
    assert classify_replay_reason_code(code) == "deprecated"
    with pytest.raises(ValueError, match="deprecated in 0.47"):
        verify_replay_state(
            caught.value,
            context,
            allow_drift=True,
            reason="ops",
            reason_code=code,
        )
    replacement_drift = verify_replay_state(
        caught.value,
        context,
        allow_drift=True,
        reason="ops",
        reason_code=replacement,
    )
    assert replacement_drift.reason_code == replacement
