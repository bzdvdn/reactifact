"""Frozen legacy canonicalization vector (do not edit the legacy module)."""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel
from reactifact.audit import data_hash
from reactifact.legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION,
    canonical_json_v1,
)


class _LegacyDecision(BaseModel):
    order_id: str
    amount: float
    currency: str
    transient: str = ""
    transient_fields: ClassVar[frozenset[str]] = frozenset({"transient"})


def test_legacy_canonical_json_v1_vector_is_frozen() -> None:
    assert CANONICALIZATION_VERSION == "canonical-json-v1"
    decision = _LegacyDecision(
        order_id="ORD-1042",
        amount=89.0,
        currency="USD",
        transient="ignored",
    )
    assert (
        canonical_json_v1(decision)
        == '{"amount": 89.0, "currency": "USD", "order_id": "ORD-1042"}'
    )
    assert (
        data_hash(decision)
        == "ec3a7724f36b6a7bd5e6ce795803839d302f2bb9da2c8482fbf7b0e559692389"
    )
