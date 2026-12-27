"""Explicit expectation waivers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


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


__all__ = ["ExpectationWaiver"]
