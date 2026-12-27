"""Explicit expectation waivers and renewal policy."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

WAIVER_DISTINCT_APPROVER_REQUIRED = "waiver_distinct_approver_required"
WAIVER_SELF_RENEWAL_REPEATED = "waiver_self_renewal_repeated"


class WaiverPolicyViolation(ValueError):
    """Raised when a waiver renewal requires a distinct approver."""

    def __init__(
        self,
        *,
        expectation_id: str,
        consumer: str,
        actor: str,
        self_renewals: int,
        threshold: int,
        reason_code: str = WAIVER_DISTINCT_APPROVER_REQUIRED,
    ) -> None:
        self.expectation_id = expectation_id
        self.consumer = consumer
        self.actor = actor
        self.self_renewals = self_renewals
        self.threshold = threshold
        self.reason_code = reason_code
        self.code = reason_code
        super().__init__(
            f"waiver renewal for expectation {expectation_id!r} on consumer "
            f"{consumer!r} by actor {actor!r} requires a distinct approver "
            f"({reason_code}: {self_renewals} consecutive self-renewals, "
            f"threshold {threshold})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "code": self.reason_code,
            "message": str(self),
            "expectation_id": self.expectation_id,
            "consumer": self.consumer,
            "actor": self.actor,
            "self_renewals": self.self_renewals,
            "threshold": self.threshold,
        }


class ExpectationWaiverPolicy(BaseModel):
    """Policy for repeated self-renewal of expectation waivers.

    `max_self_renewals` starts warning at the threshold; setting
    `require_distinct_after` rejects the next same-actor renewal past the
    threshold with `waiver_distinct_approver_required`. A different actor
    resets the consecutive self-renewal streak.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_self_renewals: int = 2
    require_distinct_after: int | None = None

    @field_validator("max_self_renewals")
    @classmethod
    def _non_negative_max(cls, value: int) -> int:
        if value < 0:
            raise ValueError("max_self_renewals must be >= 0")
        return value

    @field_validator("require_distinct_after")
    @classmethod
    def _non_negative_distinct(cls, value: int | None) -> int | None:
        if value is not None and value < 0:
            raise ValueError("require_distinct_after must be >= 0 or None")
        return value


@dataclass(frozen=True)
class WaiverRenewalStatus:
    """Derived renewal-chain status for one waiver record."""

    waiver_id: str
    expectation_id: str
    consumer: str
    actor: str
    renewal_index: int
    self_renewal_streak: int
    repeated: bool
    requires_distinct_approver: bool
    policy_violation: bool
    threshold: int | None = None
    warning_threshold: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "waiver_id": self.waiver_id,
            "expectation_id": self.expectation_id,
            "consumer": self.consumer,
            "actor": self.actor,
            "renewal_index": self.renewal_index,
            "self_renewal_streak": self.self_renewal_streak,
            "repeated": self.repeated,
            "requires_distinct_approver": self.requires_distinct_approver,
            "policy_violation": self.policy_violation,
            "threshold": self.threshold,
            "warning_threshold": self.warning_threshold,
        }


def waiver_renewal_statuses(
    waivers: Sequence[ExpectationWaiver],
    policy: ExpectationWaiverPolicy | None = None,
) -> tuple[WaiverRenewalStatus, ...]:
    """Compute renewal-chain statuses in append order per `(expectation, consumer)`."""
    active_policy = policy or ExpectationWaiverPolicy()
    state: dict[tuple[str, str], tuple[str, int, int]] = {}
    statuses: list[WaiverRenewalStatus] = []
    for waiver in waivers:
        key = (waiver.expectation_id, waiver.consumer)
        previous = state.get(key)
        if previous is None:
            renewal_index = 0
            streak = 0
        else:
            previous_actor, previous_streak, previous_index = previous
            renewal_index = previous_index + 1
            streak = previous_streak + 1 if waiver.actor == previous_actor else 0
        state[key] = (waiver.actor, streak, renewal_index)
        repeated = renewal_index > 0 and streak >= active_policy.max_self_renewals
        requires = (
            active_policy.require_distinct_after is not None
            and renewal_index > 0
            and streak >= active_policy.require_distinct_after
        )
        violation = (
            active_policy.require_distinct_after is not None
            and renewal_index > 0
            and streak > active_policy.require_distinct_after
        )
        statuses.append(
            WaiverRenewalStatus(
                waiver_id=waiver.id,
                expectation_id=waiver.expectation_id,
                consumer=waiver.consumer,
                actor=waiver.actor,
                renewal_index=renewal_index,
                self_renewal_streak=streak,
                repeated=repeated,
                requires_distinct_approver=requires,
                policy_violation=violation,
                threshold=active_policy.require_distinct_after,
                warning_threshold=active_policy.max_self_renewals,
            )
        )
    return tuple(statuses)


def check_waiver_renewal_policy(
    waivers: Sequence[ExpectationWaiver],
    *,
    expectation_id: str,
    consumer: str,
    actor: str,
    policy: ExpectationWaiverPolicy,
) -> None:
    """Raise `WaiverPolicyViolation` when a new renewal would cross the gate."""
    if policy.require_distinct_after is None:
        return
    chain = [
        waiver
        for waiver in waivers
        if waiver.expectation_id == expectation_id and waiver.consumer == consumer
    ]
    if not chain:
        return
    last_status = waiver_renewal_statuses(chain, policy)[-1]
    same_actor = chain[-1].actor == actor
    new_streak = last_status.self_renewal_streak + 1 if same_actor else 0
    if same_actor and new_streak > policy.require_distinct_after:
        raise WaiverPolicyViolation(
            expectation_id=expectation_id,
            consumer=consumer,
            actor=actor,
            self_renewals=new_streak,
            threshold=policy.require_distinct_after,
        )


class ExpectationWaiver(BaseModel):
    """Explicit, auditable waiver for one expectation/consumer pair.

    A waiver suppresses the static consumer-safety diagnostic only while
    active. Expired waivers remain in the flow description/validation report
    (with a distinct `waiver_expired` diagnostic) and renewals append a new
    immutable record rather than mutating the previous one.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    expectation_id: str
    consumer: str
    reason: str
    actor: str
    expires_at: datetime | None = None
    indefinite: bool = False
    renewed_from: str = ""

    @field_validator("id", "expectation_id", "consumer", "reason", "actor")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ExpectationWaiver fields must be non-empty")
        return value.strip()

    @model_validator(mode="after")
    def _validate_expiry(self) -> ExpectationWaiver:
        if self.indefinite and self.expires_at is not None:
            raise ValueError("an indefinite waiver must not set expires_at")
        if not self.indefinite and self.expires_at is None:
            raise ValueError("a waiver needs expires_at or explicit indefinite=True")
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


__all__ = [
    "WAIVER_DISTINCT_APPROVER_REQUIRED",
    "WAIVER_SELF_RENEWAL_REPEATED",
    "ExpectationWaiver",
    "ExpectationWaiverPolicy",
    "WaiverPolicyViolation",
    "WaiverRenewalStatus",
    "check_waiver_renewal_policy",
    "waiver_renewal_statuses",
]
