"""Frozen legacy canonicalization vector (do not edit the legacy module)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel
from reactifact.audit import CANONICALIZATION_VERSION as CURRENT_CANONICALIZATION
from reactifact.audit import canonical_json, data_hash
from reactifact.legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION,
    canonical_json_v1,
)

#: SHA-256 of the frozen legacy module source bytes. Any edit — even one that
#: keeps this test's canonicalization output unchanged — must fail CI; add a
#: new versioned module/tag instead of touching the legacy file. Rollout and
#: decision context: docs/en/migration-0.46.md §6 + examples/support/README.md.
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


def test_legacy_and_current_canonicalizers_agree_on_simple_case() -> None:
    decision = _LegacyDecision(
        order_id="ORD-1042",
        amount=89.0,
        currency="USD",
        transient="ignored",
    )
    assert canonical_json_v1(decision) == canonical_json(decision)
    assert data_hash(decision) == data_hash(
        decision,
        canonicalization=CANONICALIZATION_VERSION,
    )
    assert CURRENT_CANONICALIZATION == CANONICALIZATION_VERSION


def test_unchanged_legacy_record_resaves_byte_identically() -> None:
    decision = _LegacyDecision(
        order_id="ORD-1042",
        amount=89.0,
        currency="USD",
        transient="ignored",
    )
    canonical = canonical_json_v1(decision)
    digest = data_hash(decision)

    resaved = _LegacyDecision.model_validate_json(decision.model_dump_json())
    assert canonical_json_v1(resaved) == canonical
    assert data_hash(resaved) == digest

    touched = decision.model_copy(update={"transient": "changed on re-save"})
    assert canonical_json_v1(touched) == canonical
    assert data_hash(touched) == digest


class _WideLegacyDecision(BaseModel):
    order_id: str
    amount: float
    currency: str
    description: str
    note: str | None = None
    transient: str = ""
    transient_fields: ClassVar[frozenset[str]] = frozenset({"transient"})


#: Pinned literal bytes for the widened vector: non-ASCII description, an
#: absent optional field (serialized as null) and the excluded transient field.
#: Kept literal on purpose — never re-derive the expected bytes from the
#: canonicalizer under test.
WIDE_VECTOR_CANONICAL = (
    '{"amount": 89.0, "currency": "USD", '
    '"description": "Возврат средств — 89,00 ₽", '
    '"note": null, "order_id": "ORD-1042"}'
)
WIDE_VECTOR_SHA256 = "4210b0fa9fa8994fc299a457ba3165e695f34c3f4cfc87d0ed537cf2db48bddb"


def test_widened_legacy_vector_pins_unicode_optional_and_transient() -> None:
    decision = _WideLegacyDecision(
        order_id="ORD-1042",
        amount=89.0,
        currency="USD",
        description="Возврат средств — 89,00 ₽",
        transient="ignored",
    )
    assert canonical_json_v1(decision) == WIDE_VECTOR_CANONICAL
    assert data_hash(decision) == WIDE_VECTOR_SHA256
    # UTF-8 text is emitted literally, never \u-escaped.
    assert "\\u" not in canonical_json_v1(decision)
    assert '"note": null' in canonical_json_v1(decision)
    assert "transient" not in canonical_json_v1(decision)


def test_widened_legacy_vector_ignores_unknown_extra_field() -> None:
    raw = (
        '{"order_id": "ORD-1042", "amount": 89.0, "currency": "USD", '
        '"description": "Возврат средств — 89,00 ₽", '
        '"unknown_extra_field": "ignored"}'
    )
    parsed = _WideLegacyDecision.model_validate_json(raw)
    assert canonical_json_v1(parsed) == WIDE_VECTOR_CANONICAL
    assert data_hash(parsed) == WIDE_VECTOR_SHA256
