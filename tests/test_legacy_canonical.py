"""Frozen legacy canonicalization vector (do not edit the legacy module)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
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


def _assert_manifest_directory_match(
    fixture_dir: Path, entries: list[dict[str, Any]]
) -> None:
    entries_by_file: dict[str, str] = {}
    duplicate_files: dict[str, list[str]] = {}
    for entry in entries:
        file_name = str(entry["file"])
        entry_id = str(entry.get("id", ""))
        if file_name in entries_by_file:
            duplicate_files.setdefault(file_name, [entries_by_file[file_name]]).append(
                entry_id
            )
        else:
            entries_by_file[file_name] = entry_id
    if duplicate_files:
        file_name = sorted(duplicate_files)[0]
        ids = ", ".join(repr(value) for value in duplicate_files[file_name])
        raise AssertionError(
            f"fixture manifest duplicate entries for file {file_name!r}: {ids} "
            f"(manifest_entries={len(entries)})"
        )
    manifest_files = sorted(entries_by_file)
    actual_files = sorted(
        path.name
        for path in fixture_dir.iterdir()
        if path.is_file() and path.name not in {"manifest.json", "README.md"}
    )
    if manifest_files == actual_files:
        return
    actual_set = set(actual_files)
    for file_name in sorted(set(manifest_files) | actual_set):
        if file_name in actual_set and file_name not in entries_by_file:
            derived_id = Path(file_name).stem.replace("_", "-")
            raise AssertionError(
                f"fixture directory/manifest mismatch: fixture file "
                f"{file_name!r} (derived id {derived_id!r}) has no manifest entry "
                f"(manifest_entries={len(entries)}, fixture_files={len(actual_files)})"
            )
        if file_name in entries_by_file and file_name not in actual_set:
            entry_id = entries_by_file[file_name]
            raise AssertionError(
                f"fixture directory/manifest mismatch: manifest entry "
                f"{entry_id!r} for {file_name!r} has no fixture file "
                f"(manifest_entries={len(entries)}, fixture_files={len(actual_files)})"
            )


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
    _assert_manifest_directory_match(FIXTURE_DIR, manifest["fixtures"])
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


def test_fixture_manifest_directory_mismatch_fails_by_name(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    (tmp_path / "README.md").write_text("", encoding="utf-8")
    orphan = tmp_path / "orphan.json"
    orphan.write_text("{}", encoding="utf-8")
    with pytest.raises(AssertionError, match="orphan.json") as orphan_info:
        _assert_manifest_directory_match(tmp_path, [])
    orphan_message = str(orphan_info.value)
    assert "derived id 'orphan'" in orphan_message
    assert "manifest_entries=0, fixture_files=1" in orphan_message

    orphan.unlink()
    with pytest.raises(AssertionError, match="missing.json") as missing_info:
        _assert_manifest_directory_match(
            tmp_path, [{"id": "missing-id", "file": "missing.json"}]
        )
    message = str(missing_info.value)
    assert "missing-id" in message and "manifest_entries=1, fixture_files=0" in message

    fixture = tmp_path / "a.json"
    fixture.write_text("{}", encoding="utf-8")
    with pytest.raises(AssertionError, match="a.json"):
        _assert_manifest_directory_match(
            tmp_path,
            [
                {"id": "first-id", "file": "a.json"},
                {"id": "second-id", "file": "a.json"},
            ],
        )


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
