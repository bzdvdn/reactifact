"""Expectation stage promotion acknowledgments."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

if TYPE_CHECKING:
    from .models import AggregateExpectation, Expectation


class ExpectationStageAck(BaseModel):
    """Scoped acknowledgment of one warning→error stage promotion notice.

    An ack suppresses only the notification issue
    (`expectation_stage_promoted`); it never lowers the effective gate. It is
    bound to the exact expectation definition (`config_sha256` + `warn_until`)
    and must carry an expiry/review time or an explicit `indefinite=True`.
    Renewals append a new record with `renewed_from`.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    expectation_id: str
    config_sha256: str
    warn_until: datetime
    actor: str
    reason: str
    acknowledged_at: datetime
    expires_at: datetime | None = None
    indefinite: bool = False
    renewed_from: str = ""

    @field_validator("id", "expectation_id", "config_sha256", "actor", "reason")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ExpectationStageAck fields must be non-empty")
        return value.strip()

    @model_validator(mode="after")
    def _validate_expiry(self) -> ExpectationStageAck:
        if self.indefinite and self.expires_at is not None:
            raise ValueError("an indefinite acknowledgment must not set expires_at")
        if not self.indefinite and self.expires_at is None:
            raise ValueError(
                "an acknowledgment needs expires_at or explicit indefinite=True"
            )
        return self

    def is_active(self, *, now: datetime | None = None) -> bool:
        if self.indefinite:
            return True
        deadline = self.expires_at
        if deadline is None:  # pragma: no cover - model validation prevents this
            return False
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        return current < deadline

    def status(self, *, now: datetime | None = None) -> Literal["active", "expired"]:
        return "active" if self.is_active(now=now) else "expired"


def stage_ack_matches(
    ack: ExpectationStageAck,
    expectation: Expectation | AggregateExpectation,
) -> bool:
    """Whether an ack refers to this exact expectation definition/deadline."""
    if ack.expectation_id != expectation.id:
        return False
    if expectation.warn_until is None:
        return False
    ack_deadline = ack.warn_until
    expected_deadline = expectation.warn_until
    if ack_deadline.tzinfo is None:
        ack_deadline = ack_deadline.replace(tzinfo=UTC)
    if expected_deadline.tzinfo is None:
        expected_deadline = expected_deadline.replace(tzinfo=UTC)
    return (
        ack.config_sha256 == expectation.config_digest()
        and ack_deadline == expected_deadline
    )


def stage_ack_summary(
    acks: Iterable[ExpectationStageAck],
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Derived counts shared by validation JSON and the contracts dashboard.

    `indefinite` and `active_expiring` partition `active` (an indefinite ack
    has no expiry; an active expiring ack has `expires_at` and is still live),
    and `active` + `expired` is `total`. `active_expiring` means time-bounded
    active posture, not an arbitrary "expiring soon" window.
    """
    current = now or datetime.now(UTC)
    items = list(acks)
    active = 0
    indefinite = 0
    active_expiring = 0
    for ack in items:
        if not ack.is_active(now=current):
            continue
        active += 1
        if ack.indefinite:
            indefinite += 1
        else:
            active_expiring += 1
    return {
        "total": len(items),
        "active": active,
        "expired": len(items) - active,
        "indefinite": indefinite,
        "active_expiring": active_expiring,
    }


def _aware_utc(moment: datetime, *, field: str) -> datetime:
    if moment.tzinfo is None:
        raise ValueError(f"{field} must be timezone-aware")
    return moment.astimezone(UTC)


def _ack_deadline(ack: ExpectationStageAck) -> datetime | None:
    deadline = ack.expires_at
    if deadline is None:
        return None
    if deadline.tzinfo is None:
        return deadline.replace(tzinfo=UTC)
    return deadline.astimezone(UTC)


def _review_seconds(review_within: timedelta | int | float | None) -> int | None:
    if review_within is None:
        return None
    if isinstance(review_within, timedelta):
        seconds = review_within.total_seconds()
    else:
        seconds = float(review_within)
    value = int(seconds)
    if value <= 0 or value != seconds:
        raise ValueError("review_within must be a positive whole number of seconds")
    return value


def stage_ack_review_view(
    acks: Iterable[ExpectationStageAck],
    *,
    as_of: datetime | None = None,
    generated_at: datetime | None = None,
    review_within: timedelta | int | float | None = None,
) -> dict[str, Any]:
    """Explicit, export-safe stage-ack review view.

    With no `as_of`, this is a live server-clock view. With an explicit `as_of`,
    it is a read-only historical/as-of view; all time-derived fields are
    computed from that same timestamp and the clock assumptions are echoed.
    `expiring_soon` is opt-in via `review_within` and is never part of the
    structural summary.
    """
    items = list(acks)
    generated = _aware_utc(generated_at or datetime.now(UTC), field="generated_at")
    if as_of is None:
        viewed_at = generated
        mode = "live"
        clock = "server"
        historical = False
    else:
        viewed_at = _aware_utc(as_of, field="as_of")
        mode = "as_of"
        clock = "explicit"
        historical = True
    seconds = _review_seconds(review_within)
    review_view: dict[str, Any] = {
        "mode": mode,
        "clock": clock,
        "historical": historical,
        "legacy": False,
        "as_of": viewed_at.isoformat(),
        "generated_at": generated.isoformat(),
        "review_within_seconds": seconds,
    }
    result: dict[str, Any] = {
        "review_view": review_view,
        "summary": stage_ack_summary(items, now=viewed_at),
    }
    if seconds is not None:
        until = viewed_at + timedelta(seconds=seconds)
        soon = sorted(
            (
                ack
                for ack in items
                if ack.is_active(now=viewed_at)
                and not ack.indefinite
                and (deadline := _ack_deadline(ack)) is not None
                and deadline <= until
            ),
            key=lambda ack: (_ack_deadline(ack), ack.id),
        )
        result["expiring_soon"] = {
            "ack_ids": [ack.id for ack in soon],
            "count": len(soon),
            "expires_before": until.isoformat(),
        }
    return result


__all__ = ["ExpectationStageAck", "stage_ack_matches"]
