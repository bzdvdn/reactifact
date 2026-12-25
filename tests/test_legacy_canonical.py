"""Frozen legacy canonicalization vector (do not edit the legacy module)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel
from reactifact.audit import data_hash
from reactifact.legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION,
    canonical_json_v1,
)

#: SHA-256 of the frozen legacy module source bytes. Any edit — even one that
#: keeps this test's canonicalization output unchanged — must fail CI; add a
#: new versioned module/tag instead of touching the legacy file.
LEGACY_MODULE_SHA256 = (
    "9e09ac9ef5666b3013b2e9c30bcd66c322cbc4e973c5e5d38c39f6895b05d67e"
)


class _LegacyDecision(BaseModel):
    order_id: str
    amount: float
    currency: str
    transient: str = ""
    transient_fields: ClassVar[frozenset[str]] = frozenset({"transient"})


def test_legacy_module_blob_is_frozen() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "reactifact"
        / "legacy"
        / "canonical_json_v1.py"
    )
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert digest == LEGACY_MODULE_SHA256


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
