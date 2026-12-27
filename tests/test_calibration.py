"""Fixture-manifest extraction calibration: frozen fixtures as measurement."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from reactifact.capture import ExtractorIdentity
from reactifact.testing import (
    CalibrationStatus,
    FixtureAnchor,
    FixtureManifest,
    build_fixture_manifest,
    calibrate_extractor,
    fixture_case,
)


def test_fixture_manifest_is_frozen_and_roundtrips(tmp_path: Path) -> None:
    manifest = build_fixture_manifest(
        [
            fixture_case("a", b"alpha", expected="positive"),
            fixture_case("b", b"beta", expected="negative"),
        ],
        authored_by="curator:alice",
        scope="refund-intent",
    )
    assert manifest.authored_by == "curator:alice"
    assert manifest.manifest_sha256
    changed = build_fixture_manifest(
        [fixture_case("a", b"alpha", expected="negative")],
        authored_by="curator:alice",
        scope="refund-intent",
    )
    assert changed.manifest_sha256 != manifest.manifest_sha256

    path = tmp_path / "manifest.json"
    manifest.save(path)
    loaded = FixtureManifest.load(path)
    assert loaded.manifest_sha256 == manifest.manifest_sha256
    assert [case.id for case in loaded.cases] == ["a", "b"]


def test_calibrate_extractor_reports_rates_and_status() -> None:
    fixtures = {
        "p1": b"yes one",
        "p2": b"yes two",
        "n1": b"no one",
        "n2": b"no two",
    }
    manifest = build_fixture_manifest(
        [
            fixture_case("p1", fixtures["p1"], expected="positive"),
            fixture_case("p2", fixtures["p2"], expected="positive"),
            fixture_case("n1", fixtures["n1"], expected="negative"),
            fixture_case("n2", fixtures["n2"], expected="negative"),
        ],
        authored_by="fixture-author",
        scope="binary-label",
    )

    def extractor(raw: bytes) -> str:
        if raw == b"yes two":
            return "negative"  # false negative
        if raw == b"no one":
            return "positive"  # false positive
        return "positive" if raw.startswith(b"yes") else "negative"

    identity = ExtractorIdentity(id="rule-extractor", version="1", kind="deterministic")
    report = asyncio.run(
        calibrate_extractor(
            manifest,
            fixtures,
            extractor,
            extractor_identity=identity,
            seeds=[0, 1],
            positive_label="positive",
            negative_label="negative",
        )
    )
    assert report.manifest_sha256 == manifest.manifest_sha256
    assert report.extractor.id == "rule-extractor"
    assert report.n == 8
    assert report.seeds == [0, 1]
    assert report.failed == 0
    assert report.status == CalibrationStatus.OK
    assert report.false_negative_rate == 0.5
    assert report.false_positive_rate == 0.5
    assert report.passed == 4


def test_fixture_manifest_protocol_anchor_and_warnings(tmp_path: Path) -> None:
    anchor = FixtureAnchor(
        frozen_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
        published_ref="https://github.com/bzdvdn/reactifact/releases/tag/v0.46.0",
        witnessed_by="ci:release",
    )
    manifest = build_fixture_manifest(
        [fixture_case("a", b"alpha", expected="positive")],
        authored_by="curator:alice",
        scope="refund-intent; excludes non-USD requests",
        anchor=anchor,
    )
    assert manifest.is_anchored
    assert manifest.protocol_warnings() == []
    path = tmp_path / "anchored.json"
    manifest.save(path)
    loaded = FixtureManifest.load(path)
    assert loaded.anchor is not None
    assert loaded.anchor.frozen_at == anchor.frozen_at
    assert loaded.anchor.published_ref == anchor.published_ref
    assert loaded.manifest_sha256 == manifest.manifest_sha256

    unanchored = build_fixture_manifest([fixture_case("a", b"alpha")])
    warnings = unanchored.protocol_warnings()
    assert any("not anchored" in warning for warning in warnings)
    assert any("scope is empty" in warning for warning in warnings)
    assert any("authored_by is empty" in warning for warning in warnings)
    assert not unanchored.is_anchored

    with pytest.raises(ValueError, match="falsifiable"):
        build_fixture_manifest(
            [fixture_case("a", b"alpha")],
            authored_by="curator",
            scope="all",
        )
    with pytest.raises(ValueError, match="both frozen_at"):
        build_fixture_manifest(
            [fixture_case("a", b"alpha")],
            published_ref="commit:abc",
        )
    with pytest.raises(ValueError, match="not both"):
        build_fixture_manifest(
            [fixture_case("a", b"alpha")],
            anchor=anchor,
            frozen_at=anchor.frozen_at,
        )


def test_calibration_report_separates_fixture_and_extractor_authorship() -> None:
    manifest = build_fixture_manifest(
        [fixture_case("p1", b"yes", expected="positive")],
        authored_by="curator:alice",
        scope="binary-label; excludes empty input",
    )
    report = asyncio.run(
        calibrate_extractor(
            manifest,
            {"p1": b"yes"},
            lambda raw: "positive",
            extractor_author="team:extraction",
        )
    )
    assert report.fixture_authored_by == "curator:alice"
    assert report.extractor_author == "team:extraction"
    assert report.manifest_anchored is False
    assert report.protocol_warnings
    assert "not anchored" in report.protocol_warnings[0]


def test_calibrate_extractor_reports_missing_and_tampered_fixtures() -> None:
    raw = b"fixture"
    manifest = build_fixture_manifest(
        [fixture_case("good", raw, expected="positive"), fixture_case("bad", raw)]
    )
    report = asyncio.run(
        calibrate_extractor(
            manifest,
            {"good": raw, "bad": b"tampered"},
            lambda data: "positive",
        )
    )
    assert report.failed == 1
    assert report.status == CalibrationStatus.PARTIAL
    errors = {outcome.id: outcome.error for outcome in report.outcomes}
    assert "input_sha256" in errors["bad"]
    assert errors["good"] == ""
