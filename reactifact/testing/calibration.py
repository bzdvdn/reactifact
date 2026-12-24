"""Extraction calibration: pre-registered fixtures as a measurement, not a proof.

A fixture manifest is frozen before an extractor sees it; the calibration
report records the manifest hash, extractor identity, seeds, per-case outcomes
and false-negative/false-positive rates. Hashing the manifest makes the fixture
selection auditable, but does not make it representative — that residual is
explicitly outside the receipt.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..capture import (
    ExtractionKind,
    ExtractorIdentity,
    canonical_content_bytes,
    raw_digest,
)
from ..hashing import content_hash


class CalibrationStatus(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"


class FixtureCase(BaseModel):
    """One pre-registered fixture: id, input digest and expected label."""

    id: str
    input_sha256: str
    expected: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class FixtureManifest(BaseModel):
    """Frozen fixture set; `digest()` is the pre-registration commitment."""

    schema_version: int = 1
    cases: list[FixtureCase] = Field(default_factory=list)
    authored_by: str = ""
    scope: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    def digest(self) -> str:
        """sha256 over the canonical manifest (cases + curator + scope)."""
        return content_hash(self.model_dump(mode="json"))

    @property
    def manifest_sha256(self) -> str:
        return self.digest()

    def to_dict(self) -> dict[str, Any]:
        return {**self.model_dump(mode="json"), "manifest_sha256": self.manifest_sha256}

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> FixtureManifest:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data.pop("manifest_sha256", None)
        return cls.model_validate(data)


def fixture_case(
    fixture_id: str,
    raw: bytes,
    *,
    expected: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> FixtureCase:
    """Build one manifest case from raw fixture bytes."""
    return FixtureCase(
        id=fixture_id,
        input_sha256=raw_digest(raw),
        expected=expected,
        metadata=dict(metadata or {}),
    )


def build_fixture_manifest(
    cases: Sequence[FixtureCase],
    *,
    authored_by: str = "",
    scope: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> FixtureManifest:
    """Build a manifest whose fixture authorship is recorded separately."""
    return FixtureManifest(
        cases=list(cases),
        authored_by=authored_by,
        scope=scope,
        metadata=dict(metadata or {}),
    )


class CalibrationOutcome(BaseModel):
    """One extractor run over one fixture/seed."""

    id: str
    seed: int = 0
    expected: str = ""
    actual: str = ""
    passed: bool = False
    error: str = ""


class CalibrationReport(BaseModel):
    """Measured extraction quality on one frozen fixture manifest."""

    manifest_sha256: str
    extractor: ExtractorIdentity
    n: int = 0
    seeds: list[int] = Field(default_factory=lambda: [0])
    passed: int = 0
    failed: int = 0
    status: CalibrationStatus = CalibrationStatus.OK
    false_negative_rate: float | None = None
    false_positive_rate: float | None = None
    outcomes: list[CalibrationOutcome] = Field(default_factory=list)
    scope: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


def _label(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, (dict, list)):
        return canonical_content_bytes(value).decode("utf-8")
    return str(value)


def _accepts_seed(extractor: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(extractor).parameters
    except (TypeError, ValueError):
        return False
    return "seed" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


async def calibrate_extractor(
    manifest: FixtureManifest,
    fixtures: Mapping[str, bytes],
    extractor: Callable[..., Any] | Callable[..., Awaitable[Any]],
    *,
    extractor_identity: ExtractorIdentity | None = None,
    seeds: Sequence[int] = (0,),
    positive_label: str = "positive",
    negative_label: str = "negative",
    metadata: Mapping[str, Any] | None = None,
) -> CalibrationReport:
    """Run an extractor over a frozen manifest and return a measurement report.

    Missing fixtures, digest mismatches and extractor exceptions are counted
    as failed runs with a per-case error; mismatched outputs are measured as
    false negatives/positives. The report is calibration evidence for this
    fixture distribution, not a per-run correctness certificate.
    """
    seed_list = [int(seed) for seed in seeds] or [0]
    outcomes: list[CalibrationOutcome] = []
    declared_ids = [case.id for case in manifest.cases]
    duplicates = {item for item in declared_ids if declared_ids.count(item) > 1}
    for case in manifest.cases:
        for seed in seed_list:
            if case.id in duplicates:
                outcomes.append(
                    CalibrationOutcome(
                        id=case.id,
                        seed=seed,
                        expected=case.expected,
                        error="duplicate fixture id in manifest",
                    )
                )
                continue
            if case.id not in fixtures:
                outcomes.append(
                    CalibrationOutcome(
                        id=case.id,
                        seed=seed,
                        expected=case.expected,
                        error="missing fixture bytes",
                    )
                )
                continue
            raw = fixtures[case.id]
            if raw_digest(raw) != case.input_sha256:
                outcomes.append(
                    CalibrationOutcome(
                        id=case.id,
                        seed=seed,
                        expected=case.expected,
                        error="fixture bytes do not match input_sha256",
                    )
                )
                continue
            try:
                if _accepts_seed(extractor):
                    result = extractor(raw, seed=seed)
                else:
                    result = extractor(raw)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as exc:  # noqa: BLE001 — a failed run is measured
                outcomes.append(
                    CalibrationOutcome(
                        id=case.id,
                        seed=seed,
                        expected=case.expected,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                continue
            actual = _label(result)
            outcomes.append(
                CalibrationOutcome(
                    id=case.id,
                    seed=seed,
                    expected=case.expected,
                    actual=actual,
                    passed=actual == case.expected,
                )
            )
    failed = sum(1 for outcome in outcomes if outcome.error)
    passed = sum(1 for outcome in outcomes if outcome.passed)
    positives = [o for o in outcomes if o.expected == positive_label]
    negatives = [o for o in outcomes if o.expected == negative_label]
    fn_rate = (
        sum(1 for o in positives if o.error or o.actual != positive_label)
        / len(positives)
        if positives
        else None
    )
    fp_rate = (
        sum(1 for o in negatives if not o.error and o.actual == positive_label)
        / len(negatives)
        if negatives
        else None
    )
    if not outcomes or failed == len(outcomes):
        status = CalibrationStatus.FAILED
    elif failed:
        status = CalibrationStatus.PARTIAL
    else:
        status = CalibrationStatus.OK
    identity = extractor_identity or ExtractorIdentity(
        id=getattr(extractor, "__qualname__", type(extractor).__name__),
        kind=ExtractionKind.DETERMINISTIC,
    )
    return CalibrationReport(
        manifest_sha256=manifest.manifest_sha256,
        extractor=identity,
        n=len(outcomes),
        seeds=seed_list,
        passed=passed,
        failed=failed,
        status=status,
        false_negative_rate=fn_rate,
        false_positive_rate=fp_rate,
        outcomes=outcomes,
        scope=manifest.scope,
        metadata=dict(metadata or {}),
    )


__all__ = [
    "CalibrationOutcome",
    "CalibrationReport",
    "CalibrationStatus",
    "FixtureCase",
    "FixtureManifest",
    "build_fixture_manifest",
    "calibrate_extractor",
    "fixture_case",
]
