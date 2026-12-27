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
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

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


_VAGUE_SCOPES = frozenset(
    {"all", "*", "any", "anything", "everything", "general", "universal"}
)


class FixtureCase(BaseModel):
    """One pre-registered fixture: id, input digest and expected label."""

    id: str
    input_sha256: str
    expected: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class FixtureAnchor(BaseModel):
    """Witnessed pre-registration anchor for a fixture manifest.

    The framework records the anchor but cannot prove that the timestamp or
    publication reference was truthful; callers should pin a release, commit
    or receipt URL that existed before extractor outputs were inspected.
    """

    model_config = {"extra": "forbid"}

    frozen_at: datetime
    published_ref: str
    witnessed_by: str = ""

    @field_validator("published_ref")
    @classmethod
    def _non_empty_ref(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("published_ref must be non-empty")
        return value


class FixtureManifest(BaseModel):
    """Frozen fixture set; `digest()` is the pre-registration commitment."""

    schema_version: int = 1
    cases: list[FixtureCase] = Field(default_factory=list)
    #: Fixture authorship only; extractor authorship stays in the report side.
    authored_by: str = ""
    scope: str = ""
    #: Optional witnessed anchor: frozen_at + published reference before output.
    anchor: FixtureAnchor | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("scope")
    @classmethod
    def _falsifiable_scope(cls, value: str) -> str:
        stripped = value.strip()
        if stripped.lower() in _VAGUE_SCOPES:
            raise ValueError(
                "scope must name a falsifiable population and its boundaries, "
                f"not {value!r}"
            )
        return stripped

    @property
    def is_anchored(self) -> bool:
        return self.anchor is not None

    def protocol_warnings(self) -> list[str]:
        """Explicit gaps in the pre-registration protocol for this manifest."""
        warnings: list[str] = []
        if self.anchor is None:
            warnings.append(
                "manifest is not anchored: record frozen_at and published_ref "
                "before inspecting extractor output"
            )
        if not self.scope:
            warnings.append(
                "manifest scope is empty: state a falsifiable fixture "
                "population and its exclusions"
            )
        if not self.authored_by:
            warnings.append(
                "manifest authored_by is empty: record fixture authorship "
                "separately from extractor authorship"
            )
        return warnings

    def digest(self) -> str:
        """sha256 over the canonical manifest (cases + curator + scope + anchor)."""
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
    anchor: FixtureAnchor | None = None,
    frozen_at: datetime | None = None,
    published_ref: str = "",
    witnessed_by: str = "",
) -> FixtureManifest:
    """Build a manifest whose fixture authorship is recorded separately.

    Pass `anchor=` (or the convenience `frozen_at`/`published_ref` fields) to
    record a witnessed pre-registration anchor. `published_ref` and
    `witnessed_by` require `frozen_at`/`published_ref` respectively, so an
    audit can distinguish an anchored run from an unanchored one.
    """
    if anchor is not None and (frozen_at is not None or published_ref or witnessed_by):
        raise ValueError("pass anchor= or anchor fields, not both")
    if anchor is None and (frozen_at is not None or published_ref or witnessed_by):
        if frozen_at is None or not published_ref.strip():
            raise ValueError(
                "an anchor requires both frozen_at and a non-empty published_ref"
            )
        anchor = FixtureAnchor(
            frozen_at=frozen_at,
            published_ref=published_ref,
            witnessed_by=witnessed_by,
        )
    return FixtureManifest(
        cases=list(cases),
        authored_by=authored_by,
        scope=scope,
        anchor=anchor,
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
    #: Fixture authorship (from the manifest) and extractor authorship are
    #: deliberately separate fields rather than one blended `author`.
    fixture_authored_by: str = ""
    extractor_author: str = ""
    manifest_anchored: bool = False
    protocol_warnings: list[str] = Field(default_factory=list)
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
    extractor_author: str = "",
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
        fixture_authored_by=manifest.authored_by,
        extractor_author=extractor_author,
        manifest_anchored=manifest.is_anchored,
        protocol_warnings=manifest.protocol_warnings(),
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
    "FixtureAnchor",
    "FixtureCase",
    "FixtureManifest",
    "build_fixture_manifest",
    "calibrate_extractor",
    "fixture_case",
]
