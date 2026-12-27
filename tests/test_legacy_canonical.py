"""Frozen legacy canonicalization vector (do not edit the legacy module)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel
from reactifact.audit import CANONICALIZATION_VERSION as CURRENT_CANONICALIZATION
from reactifact.audit import canonical_json, data_hash
from reactifact.legacy.canonical_json_v1 import (
    CANONICALIZATION_VERSION,
    canonical_json_v1,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "legacy_canonical_json_v1"
FIXTURE_MANIFEST = FIXTURE_DIR / "manifest.json"
WIDE_FIXTURE_ID = "wide-unicode-optional-unknown"


class _LegacyDecision(BaseModel):
    order_id: str
    amount: float
    currency: str
    transient: str = ""
    transient_fields: ClassVar[frozenset[str]] = frozenset({"transient"})


def _load_manifest() -> dict[str, Any]:
    return json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))


def _load_wide_fixture() -> tuple[dict[str, Any], dict[str, Any], Path]:
    manifest = _load_manifest()
    entry = next(item for item in manifest["fixtures"] if item["id"] == WIDE_FIXTURE_ID)
    path = FIXTURE_DIR / entry["file"]
    fixture = json.loads(path.read_text(encoding="utf-8"))
    return manifest, entry, fixture


def test_legacy_module_blob_is_frozen() -> None:
    manifest = _load_manifest()
    legacy = manifest["legacy_module"]
    source = ROOT / legacy["path"]
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert digest == legacy["sha256"], (
        f"legacy module blob hash mismatch: actual={digest}, "
        f"manifest={legacy['sha256']}"
    )


def test_golden_fixture_manifest_and_hashes_are_consistent() -> None:
    manifest = _load_manifest()
    assert manifest["schema_version"] == 1
    assert manifest["canonicalization"] == CANONICALIZATION_VERSION
    assert manifest["fixtures"]
    for entry in manifest["fixtures"]:
        path = FIXTURE_DIR / entry["file"]
        raw = path.read_bytes()
        actual_file_sha = hashlib.sha256(raw).hexdigest()
        assert actual_file_sha == entry["file_sha256"], (
            f"golden fixture file hash mismatch for {entry['file']}: "
            f"actual={actual_file_sha}, manifest={entry['file_sha256']}"
        )
        fixture = json.loads(raw)
        assert fixture["schema_version"] == manifest["schema_version"] == 1
        assert fixture["canonicalization"] == manifest["canonicalization"]
        assert fixture["canonicalization"] == CANONICALIZATION_VERSION
        assert fixture["fixture_id"] == entry["id"]
        canonical_bytes = fixture["canonical_bytes"].encode("utf-8")
        actual_canonical_sha = hashlib.sha256(canonical_bytes).hexdigest()
        assert actual_canonical_sha == fixture["canonical_sha256"], (
            f"golden canonical bytes hash mismatch for {entry['file']}: "
            f"actual={actual_canonical_sha}, "
            f"fixture={fixture['canonical_sha256']}"
        )
        assert entry["canonical_sha256"] == fixture["canonical_sha256"]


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


#: Pinned literal bytes for the widened vector live in
#: `tests/fixtures/legacy_canonical_json_v1/` (header + manifest hashes). The
#: test compares canonicalizer output to those bytes; it never derives the
#: expected value from the canonicalizer under test.
def test_widened_legacy_vector_pins_unicode_optional_and_transient() -> None:
    _, entry, fixture = _load_wide_fixture()
    canonical = fixture["canonical_bytes"]
    digest = entry["canonical_sha256"]
    decision = _WideLegacyDecision(
        order_id="ORD-1042",
        amount=89.0,
        currency="USD",
        description="Возврат средств — 89,00 ₽",
        transient="ignored",
    )
    assert canonical_json_v1(decision) == canonical
    assert data_hash(decision) == digest
    # UTF-8 text is emitted literally, never \u-escaped.
    assert "\\u" not in canonical_json_v1(decision)
    assert '"note": null' in canonical_json_v1(decision)
    assert "transient" not in canonical_json_v1(decision)


def test_widened_legacy_vector_ignores_unknown_extra_field() -> None:
    _, entry, fixture = _load_wide_fixture()
    canonical = fixture["canonical_bytes"]
    digest = entry["canonical_sha256"]
    raw = (
        '{"order_id": "ORD-1042", "amount": 89.0, "currency": "USD", '
        '"description": "Возврат средств — 89,00 ₽", '
        '"unknown_extra_field": "ignored"}'
    )
    parsed = _WideLegacyDecision.model_validate_json(raw)
    assert canonical_json_v1(parsed) == canonical
    assert data_hash(parsed) == digest
    # The unknown extra field is not preserved by the model and cannot leak
    # into canonical bytes or change the digest on re-save.
    resaved = _WideLegacyDecision.model_validate_json(parsed.model_dump_json())
    assert canonical_json_v1(resaved) == canonical
    assert data_hash(resaved) == digest
    assert "unknown_extra_field" not in canonical
