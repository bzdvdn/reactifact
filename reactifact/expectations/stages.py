"""Expectation stage promotion acknowledgments."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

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


__all__ = ["ExpectationStageAck", "stage_ack_matches"]
