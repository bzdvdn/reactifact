"""Replay reason codes: namespaced registry, strict writes, tolerant reads."""

from __future__ import annotations

import pytest
from reactifact import (
    CORE_REPLAY_REASON_CODES,
    ReplayDrift,
    ReplayReasonCodeEntry,
    classify_replay_reason_code,
    deprecate_replay_reason_code,
    export_replay_reason_codes,
    register_replay_reason_code,
)


def test_core_registry_is_populated_and_classified() -> None:
    codes = {entry.code for entry in CORE_REPLAY_REASON_CODES}
    assert {"core.operator_override", "core.upstream_refresh"} <= codes
    assert all(entry.code.startswith("core.") for entry in CORE_REPLAY_REASON_CODES)
    assert all(
        entry.description and not entry.deprecated_since
        for entry in CORE_REPLAY_REASON_CODES
    )
    assert classify_replay_reason_code("core.operator_override") == "active"
    assert classify_replay_reason_code("") == ""


@pytest.mark.parametrize(
    "bad",
    [
        "manual_review",
        "core",
        "core.",
        "core.Upper",
        "app..x",
        "other.x.y",
        "app.x",
        "app.x.",
        "core.foo bar",
    ],
)
def test_reason_code_shape_must_be_namespaced_snake_case(bad: str) -> None:
    with pytest.raises(ValueError, match="namespaced"):
        register_replay_reason_code(bad)


def test_register_deprecate_export_and_read_tolerant_classification() -> None:
    code = "app.registrytest.manual_review"
    replacement = "app.registrytest.operator_review"

    entry = register_replay_reason_code(code, description="manual review accepted")
    assert isinstance(entry, ReplayReasonCodeEntry)
    assert entry.code == code
    assert classify_replay_reason_code(code) == "active"
    with pytest.raises(ValueError, match="already registered"):
        register_replay_reason_code(code)

    register_replay_reason_code(replacement, description="operator override")
    deprecated = deprecate_replay_reason_code(
        code, since="0.47", replaced_by=replacement
    )
    assert deprecated.deprecated_since == "0.47"
    assert deprecated.replaced_by == replacement
    assert classify_replay_reason_code(code) == "deprecated"
    with pytest.raises(ValueError, match="already deprecated"):
        deprecate_replay_reason_code(code, since="0.48")
    with pytest.raises(ValueError, match="unknown reason code"):
        deprecate_replay_reason_code("app.registrytest.missing", since="0.47")
    with pytest.raises(ValueError, match="not a registered reason code"):
        register_replay_reason_code(
            "app.registrytest.bad_ref", replaced_by="app.registrytest.missing"
        )
    with pytest.raises(ValueError, match="cannot replace itself"):
        register_replay_reason_code(
            "app.registrytest.self", replaced_by="app.registrytest.self"
        )

    exported = export_replay_reason_codes()
    by_code = {row["code"]: row for row in exported}
    assert list(by_code) == sorted(by_code)
    assert by_code[code]["deprecated_since"] == "0.47"
    assert by_code[code]["replaced_by"] == replacement
    assert by_code[code]["description"] == "manual review accepted"
    assert by_code[replacement]["deprecated_since"] == ""
    assert "core.operator_override" in by_code


def test_unknown_future_reason_code_is_preserved_and_surfaced_unclassified() -> None:
    drift = ReplayDrift(
        expected_sha256="a",
        actual_sha256="b",
        hash_matches=False,
        reason_code="app.future.v9_reason",
    )
    assert drift.reason_code == "app.future.v9_reason"
    assert drift.reason_code_status == "unclassified"
    payload = drift.to_dict()
    assert payload["reason_code"] == "app.future.v9_reason"
    assert payload["reason_code_status"] == "unclassified"

    loaded = ReplayDrift.model_validate_json(drift.model_dump_json())
    assert loaded.reason_code == "app.future.v9_reason"
    assert loaded.reason_code_status == "unclassified"

    legacy = ReplayDrift(expected_sha256="a", actual_sha256="b", hash_matches=True)
    assert legacy.reason_code == ""
    assert legacy.reason_code_status == ""
    assert "reason_code_status" not in legacy.to_dict()
