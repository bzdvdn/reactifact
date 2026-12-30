"""Quarantine disposition queue and explicit retention pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel
from reactifact import (
    Context,
    QuarantineMarker,
    QuarantineRetentionPolicy,
    Tombstone,
    prune_quarantine,
    quarantine_dispositions,
    quarantine_markers,
    quarantine_queue,
    record_quarantine_compensation,
    record_quarantine_disposition,
)


class Payment(BaseModel):
    amount: int


NOW = datetime(2026, 2, 1, 12, 0, 0, tzinfo=UTC)
OLD = NOW - timedelta(days=10)
RECENT = NOW - timedelta(days=1)


def _put(
    context: Context, data: BaseModel, artifact_id: str, *, created: datetime
) -> Any:
    artifact = context.create(data, id=artifact_id)
    object.__setattr__(artifact, "created_at", created)
    return artifact


def _marker(
    context: Context,
    target_id: str,
    *,
    marker_id: str,
    created: datetime = OLD,
    propagated_from: str = "",
) -> Any:
    return _put(
        context,
        QuarantineMarker(
            expectation_id="positive-amount",
            artifact_id=target_id,
            artifact_type="Payment",
            artifact_type_id="Payment",
            reason="must be positive",
            propagated_from=propagated_from,
        ),
        marker_id,
        created=created,
    )


def test_quarantine_queue_and_explicit_dispositions() -> None:
    context = Context()
    payment = _put(context, Payment(amount=-5), "pay:1", created=OLD)
    marker = _marker(context, payment.id, marker_id="quarantine:pay")
    propagated = _marker(
        context,
        payment.id,
        marker_id="quarantine:propagated",
        propagated_from=payment.id,
    )
    assert {m.id for m in quarantine_markers(context)} == {
        marker.id,
        propagated.id,
    }
    assert {m.id for m in quarantine_queue(context)} == {
        marker.id,
        propagated.id,
    }
    assert [m.id for m in quarantine_queue(context, include_propagated=False)] == [
        marker.id
    ]

    first = record_quarantine_disposition(
        context,
        marker.id,
        disposition="acknowledged",
        actor="team:ops",
        reason="reviewed manually",
        note="keep until next billing window",
    )
    assert first.id == f"quarantine-disposition:{marker.id}:1"
    assert first.data.disposition == "acknowledged"
    assert [m.id for m in quarantine_queue(context)] == [propagated.id]
    second = record_quarantine_disposition(
        context,
        marker.id,
        disposition="released",
        actor="team:ops",
        reason="false positive",
    )
    assert second.id == f"quarantine-disposition:{marker.id}:2"
    assert [
        d.data.disposition for d in quarantine_dispositions(context, marker.id)
    ] == [
        "acknowledged",
        "released",
    ]

    compensation = record_quarantine_compensation(
        context, propagated.id, actor="team:ops", reason="manual refund"
    )
    assert compensation.data.marker_id == propagated.id
    assert quarantine_queue(context) == []

    with pytest.raises(ValueError, match="quarantine disposition must be one of"):
        record_quarantine_disposition(
            context,
            marker.id,
            disposition="nonsense",  # type: ignore[arg-type]
            actor="a",
            reason="r",
        )
    with pytest.raises(ValueError, match="unknown quarantine marker"):
        record_quarantine_disposition(
            context,
            "missing",
            disposition="acknowledged",
            actor="a",
            reason="r",
        )


def test_prune_quarantine_default_refuses_unresolved_and_dry_run_digest() -> None:
    context = Context()
    old = _put(context, Payment(amount=-5), "pay:old", created=OLD)
    recent = _put(context, Payment(amount=-2), "pay:recent", created=RECENT)
    old_marker = _marker(context, old.id, marker_id="quarantine:old", created=OLD)
    recent_marker = _marker(
        context, recent.id, marker_id="quarantine:recent", created=RECENT
    )

    policy = QuarantineRetentionPolicy(max_age_days=7)
    report = prune_quarantine(context, now=NOW, policy=policy)
    assert report.dry_run
    assert report.as_of == NOW.isoformat()
    assert report.cutoff == (NOW - timedelta(days=7)).isoformat()
    assert report.total_markers == 2
    assert report.selected == []
    assert report.selected_count == 0
    assert report.candidate_count == 0
    assert report.refused == [
        {
            "key": old_marker.id,
            "marker_id": old_marker.id,
            "artifact_id": old.id,
            "reason": "unresolved",
        }
    ]
    assert report.digest
    assert {marker.id for marker in quarantine_queue(context)} == {
        old_marker.id,
        recent_marker.id,
    }
    assert context.get(old.id) is not None

    same = prune_quarantine(context, now=NOW, policy=policy)
    assert same.digest == report.digest
    later = prune_quarantine(context, now=NOW + timedelta(seconds=1), policy=policy)
    assert later.digest != report.digest


def test_prune_quarantine_expire_erases_payload_keeps_marker_and_audit() -> None:
    context = Context()
    old = _put(context, Payment(amount=-5), "pay:old", created=OLD)
    recent = _put(context, Payment(amount=-2), "pay:recent", created=RECENT)
    old_marker = _marker(context, old.id, marker_id="quarantine:old", created=OLD)
    recent_marker = _marker(
        context, recent.id, marker_id="quarantine:recent", created=RECENT
    )
    policy = QuarantineRetentionPolicy(max_age_days=7, unresolved="expire")

    dry = prune_quarantine(context, policy=policy, now=NOW, dry_run=True)
    assert dry.selected == [
        {
            "key": old_marker.id,
            "marker_id": old_marker.id,
            "artifact_id": old.id,
        }
    ]
    assert dry.selected_count == 1
    assert dry.candidate_count == 1
    assert dry.erased_count == 0
    assert context.get(old.id) is not None

    applied = prune_quarantine(context, policy=policy, now=NOW, dry_run=False)
    assert applied.dry_run is False
    assert applied.digest == dry.digest
    assert applied.erased_count == 1
    assert context.get(old.id) is None
    tombstone = context.get(f"tombstone:{old.id}")
    assert tombstone is not None
    assert isinstance(tombstone.data, Tombstone)
    assert tombstone.data.artifact_id == old.id
    assert tombstone.data.reason == "quarantine-retention"
    # Marker/audit evidence remains and the queue no longer lists the expired one.
    assert [m.id for m in quarantine_markers(context, old.id)] == [old_marker.id]
    assert [m.id for m in quarantine_queue(context)] == [recent_marker.id]
    assert (
        quarantine_dispositions(context, old_marker.id)[0].data.disposition == "expired"
    )
    assert quarantine_dispositions(context, old_marker.id)[0].data.actor == (
        "quarantine-retention"
    )


def test_prune_quarantine_protected_missing_payload_and_grouped_markers() -> None:
    context = Context()
    protected_target = _put(context, Payment(amount=-4), "pay:protected", created=OLD)
    protected_marker = _marker(
        context, protected_target.id, marker_id="quarantine:protected"
    )
    record_quarantine_disposition(
        context,
        protected_marker.id,
        disposition="released",
        actor="ops",
        reason="reviewed",
    )
    unresolved_target = _put(context, Payment(amount=-3), "pay:unresolved", created=OLD)
    resolved_marker = _marker(
        context, unresolved_target.id, marker_id="quarantine:a-resolved"
    )
    unresolved_marker = _marker(
        context, unresolved_target.id, marker_id="quarantine:b-unresolved"
    )
    record_quarantine_disposition(
        context,
        resolved_marker.id,
        disposition="acknowledged",
        actor="ops",
        reason="reviewed",
    )
    missing_marker = _marker(context, "pay:missing", marker_id="quarantine:missing")

    report = prune_quarantine(
        context,
        policy=QuarantineRetentionPolicy(max_age_days=7, unresolved="refuse"),
        now=NOW,
        protected_ids={protected_target.id},
    )
    refused = {(row["marker_id"], row["reason"]) for row in report.refused}
    assert refused == {
        (protected_marker.id, "protected_id"),
        (resolved_marker.id, "blocked_by_unresolved"),
        (unresolved_marker.id, "unresolved"),
        (missing_marker.id, "missing_payload"),
    }
    assert context.get(protected_target.id) is not None
    assert context.get(unresolved_target.id) is not None

    # With explicit expire, the grouped target is erased and the unresolved
    # marker is recorded as expired; the already-resolved marker stays as is.
    applied = prune_quarantine(
        context,
        policy=QuarantineRetentionPolicy(max_age_days=7, unresolved="expire"),
        now=NOW,
        dry_run=False,
        protected_ids={protected_target.id},
    )
    assert applied.erased_count == 1
    assert context.get(unresolved_target.id) is None
    assert quarantine_dispositions(context, unresolved_marker.id)[
        0
    ].data.disposition == ("expired")
    assert quarantine_dispositions(context, resolved_marker.id)[0].data.disposition == (
        "acknowledged"
    )


def test_prune_quarantine_keep_markers_false_and_policy_validation() -> None:
    context = Context()
    target = _put(context, Payment(amount=-5), "pay:drop", created=OLD)
    marker = _marker(context, target.id, marker_id="quarantine:drop")
    record_quarantine_disposition(
        context, marker.id, disposition="released", actor="ops", reason="reviewed"
    )
    applied = prune_quarantine(
        context,
        policy=QuarantineRetentionPolicy(
            max_age_days=7, unresolved="refuse", keep_markers=False
        ),
        now=NOW,
        dry_run=False,
    )
    assert applied.erased_count == 1
    assert context.get(target.id) is None
    assert quarantine_markers(context, target.id) == []
    marker_tombstone = context.get(f"tombstone:{marker.id}")
    assert marker_tombstone is not None
    assert isinstance(marker_tombstone.data, Tombstone)

    with pytest.raises(ValueError, match="max_age_days must be >= 0"):
        QuarantineRetentionPolicy(max_age_days=-1)
    with pytest.raises(ValueError, match="max_fraction must be in"):
        QuarantineRetentionPolicy(max_fraction=0)
    with pytest.raises(ValueError, match="max_fraction must be in"):
        QuarantineRetentionPolicy(max_fraction=1.5)
    with pytest.raises(ValueError, match="absolute_limit must be >= 0"):
        QuarantineRetentionPolicy(absolute_limit=-1)
    with pytest.raises(ValueError):
        QuarantineRetentionPolicy(unresolved="bad")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="policy must be a QuarantineRetentionPolicy"):
        prune_quarantine(context, policy="bad")  # type: ignore[arg-type]
