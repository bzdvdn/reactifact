"""Expectation models, manifest and versioned registry."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..hashing import content_hash
from ._type_ref import (
    ArtifactTypeField,
    _artifact_type_name,
    _canonical_expectation_payload,
    _normalize_artifact_type_input,
)


class ExpectationOp(StrEnum):
    """Machine-readable comparison kinds for typed expectations."""

    EQ = "eq"
    NE = "ne"
    IN = "in"
    NOT_IN = "not_in"
    EXISTS = "exists"
    NOT_EXISTS = "not_exists"
    GT = "gt"
    GE = "ge"
    LT = "lt"
    LE = "le"
    CONTAINS = "contains"
    MATCHES = "matches"


class AggregateOp(StrEnum):
    """Aggregate reductions over multiple artifacts of one type."""

    COUNT = "count"
    SUM = "sum"
    MIN = "min"
    MAX = "max"
    MEAN = "mean"
    ALL = "all"
    ANY = "any"
    DISTINCT_COUNT = "distinct_count"


class ExpectationAction(StrEnum):
    """What to do when an expectation fails."""

    BLOCK = "block"
    FLAG = "flag"
    QUARANTINE = "quarantine"


class Expectation(BaseModel):
    """One typed expectation over a produced artifact (or a dotted field)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str = ""
    #: Artifact model class (or its name/type id). Empty applies to every model.
    artifact_type: ArtifactTypeField = ""
    #: Canonical `type_id_of(model)` identity; empty keeps legacy name matching.
    artifact_type_id: str = ""
    #: Dotted attribute/key path; empty checks the whole artifact data.
    field: str = ""
    op: ExpectationOp
    value: Any = None
    message: str = ""
    #: Consumer-lint gate severity (`warning` by default, promote per expectation
    #: to `error` once every consumer has acknowledged or waived it). Runtime
    #: failure behavior is still controlled by `ExpectationAction`.
    severity: Literal["warning", "error"] = "warning"
    #: Optional auto-promotion time for `severity="warning"`; validation treats
    #: the gate as `error` once this instant has passed.
    warn_until: datetime | None = None
    #: Optional owner to route a stage-promotion notice to (CI/dashboard hook;
    #: core does not send messages itself).
    owner: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_artifact_type(cls, data: Any) -> Any:
        return _normalize_artifact_type_input(data)

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Expectation id must be non-empty")
        return value

    @field_validator("artifact_type", mode="before")
    @classmethod
    def _artifact_name(cls, value: Any) -> Any:
        if isinstance(value, type):
            return value.__name__
        return value

    @field_validator("artifact_type_id")
    @classmethod
    def _clean_artifact_type_id(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _validate_artifact_type_id(self) -> Expectation:
        if self.artifact_type_id and not _artifact_type_name(self.artifact_type):
            raise ValueError(
                "artifact_type_id requires a non-empty artifact_type display name"
            )
        return self

    @model_validator(mode="after")
    def _validate_op(self) -> Expectation:
        if self.op is ExpectationOp.MATCHES and not isinstance(self.value, str):
            raise ValueError("MATCHES expects a regex string value")
        if self.op in {ExpectationOp.IN, ExpectationOp.NOT_IN} and not isinstance(
            self.value, (list, tuple, set, frozenset, dict, str)
        ):
            raise ValueError("IN/NOT_IN expects a sequence/mapping/string value")
        return self

    def effective_severity(
        self, *, now: datetime | None = None
    ) -> Literal["warning", "error"]:
        """Severity of the consumer-lint diagnostic at `now` (UTC)."""
        if self.severity == "error":
            return "error"
        if self.warn_until is None:
            return "warning"
        current = now or datetime.now(UTC)
        deadline = self.warn_until
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return "error" if current >= deadline else "warning"

    def is_promoted(self, *, now: datetime | None = None) -> bool:
        """Whether a warning-stage deadline has passed and promoted the gate."""
        return (
            self.severity == "warning" and self.effective_severity(now=now) == "error"
        )

    def config_digest(self) -> str:
        """Content identity of this expectation definition (for stage acks)."""
        return content_hash(
            _canonical_expectation_payload(self),
            domain="reactifact-expectation-config-v1",
        )


class AggregateExpectation(BaseModel):
    """One typed expectation over an aggregate of all artifacts of a type.

    Unlike `Expectation` (which sees only one node's produced value pre-commit),
    `AggregateExpectation` spans all matching artifacts in the Context (plus the
    pending produced value when evaluated on a node). Example: every
    `MessageGrade` exists and the aggregate verdict is `pass`.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str = ""
    artifact_type: ArtifactTypeField
    artifact_type_id: str = ""
    field: str = ""
    aggregate: AggregateOp
    op: ExpectationOp
    value: Any = None
    message: str = ""
    severity: Literal["warning", "error"] = "warning"
    warn_until: datetime | None = None
    owner: str = ""

    @model_validator(mode="before")
    @classmethod
    def _normalize_artifact_type(cls, data: Any) -> Any:
        return _normalize_artifact_type_input(data)

    @field_validator("id", "artifact_type")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("AggregateExpectation id/artifact_type must be non-empty")
        return value

    @field_validator("artifact_type", mode="before")
    @classmethod
    def _artifact_name(cls, value: Any) -> Any:
        if isinstance(value, type):
            return value.__name__
        return value

    @field_validator("artifact_type_id")
    @classmethod
    def _clean_artifact_type_id(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _validate_op(self) -> AggregateExpectation:
        if self.op is ExpectationOp.MATCHES and not isinstance(self.value, str):
            raise ValueError("MATCHES expects a regex string value")
        if self.op in {ExpectationOp.IN, ExpectationOp.NOT_IN} and not isinstance(
            self.value, (list, tuple, set, frozenset, dict, str)
        ):
            raise ValueError("IN/NOT_IN expects a sequence/mapping/string value")
        if self.aggregate is AggregateOp.ALL and not isinstance(self.value, bool):
            raise ValueError("ALL expects a bool value")
        if self.aggregate is AggregateOp.ANY and not isinstance(self.value, bool):
            raise ValueError("ANY expects a bool value")
        return self

    def effective_severity(
        self, *, now: datetime | None = None
    ) -> Literal["warning", "error"]:
        if self.severity == "error":
            return "error"
        if self.warn_until is None:
            return "warning"
        current = now or datetime.now(UTC)
        deadline = self.warn_until
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return "error" if current >= deadline else "warning"

    def is_promoted(self, *, now: datetime | None = None) -> bool:
        return (
            self.severity == "warning" and self.effective_severity(now=now) == "error"
        )

    def config_digest(self) -> str:
        return content_hash(
            _canonical_expectation_payload(self),
            domain="reactifact-expectation-config-v1",
        )


class ExpectationResult(BaseModel):
    """Typed outcome of evaluating one expectation against one artifact."""

    expectation_id: str
    artifact_id: str = ""
    artifact_type: str = ""
    artifact_type_id: str = ""
    artifact_version: int = 0
    passed: bool
    op: ExpectationOp
    field: str = ""
    expected: str = ""
    actual: str = ""
    message: str = ""
    manifest_sha256: str = ""
    aggregate: str = ""


class ExpectationViolation(RuntimeError):
    """Raised when an expectation with BLOCK action fails pre-commit."""

    def __init__(self, result: ExpectationResult) -> None:
        self.result = result
        self.expectation_id = result.expectation_id
        self.artifact_id = result.artifact_id
        self.manifest_sha256 = result.manifest_sha256
        super().__init__(
            f"expectation {result.expectation_id!r} failed on "
            f"{result.artifact_type or 'artifact'} {result.artifact_id!r}: "
            f"{result.message}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": type(self).__name__,
            "message": str(self),
            "result": self.result.model_dump(mode="json"),
        }


class ExpectationManifest(BaseModel):
    """Content-addressed pre-registration of a Flow's expectations."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    expectations: list[Expectation] = Field(default_factory=list)
    aggregates: list[AggregateExpectation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> ExpectationManifest:
        ids = [item.id for item in self.expectations] + [
            item.id for item in self.aggregates
        ]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"duplicate expectation id(s): {', '.join(duplicates)}")
        return self

    def digest(self) -> str:
        payload = self.model_dump(mode="json")
        payload["expectations"] = sorted(
            (_canonical_expectation_payload(item) for item in self.expectations),
            key=lambda item: item["id"],
        )
        if self.aggregates:
            payload["aggregates"] = sorted(
                (_canonical_expectation_payload(item) for item in self.aggregates),
                key=lambda item: item["id"],
            )
        else:
            # Preserve 0.46 manifest hashes for manifests without aggregates.
            payload.pop("aggregates", None)
        return content_hash(payload, domain="reactifact-expectations-v1")

    @property
    def manifest_sha256(self) -> str:
        return self.digest()

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.model_dump(mode="json"),
            "manifest_sha256": self.manifest_sha256,
        }


def build_expectation_manifest(
    expectations: Sequence[Expectation],
    aggregates: Sequence[AggregateExpectation] = (),
) -> ExpectationManifest:
    """Build a deterministic manifest (sorted by expectation id)."""
    return ExpectationManifest(
        expectations=sorted(expectations, key=lambda item: item.id),
        aggregates=sorted(aggregates, key=lambda item: item.id),
    )


class ExpectationRegistry:
    """Versioned registry of expectation definitions.

    Codes stay stable per `(id, version)`; resolving a version returns an
    immutable copy and a manifest can reference explicit versions. This lets a
    flow pin `refund-currency@2` while an older receipt still verifies against
    `refund-currency@1`.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], Expectation | AggregateExpectation] = {}

    @staticmethod
    def _require_version(version: str) -> str:
        cleaned = version.strip()
        if not cleaned:
            raise ValueError("expectation registry version must be non-empty")
        return cleaned

    def register(
        self,
        expectation: Expectation | AggregateExpectation,
        *,
        version: str = "1",
    ) -> Expectation | AggregateExpectation:
        key = (expectation.id, self._require_version(version))
        if key in self._entries:
            raise ValueError(
                f"expectation {expectation.id!r} version {key[1]!r} already registered"
            )
        self._entries[key] = expectation
        return expectation

    def get(
        self,
        expectation_id: str,
        *,
        version: str = "1",
    ) -> Expectation | AggregateExpectation:
        key = (expectation_id, self._require_version(version))
        if key not in self._entries:
            raise KeyError(f"unknown expectation {expectation_id!r} version {key[1]!r}")
        return self._entries[key]

    def versions(self, expectation_id: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                version
                for (item_id, version) in self._entries
                if item_id == expectation_id
            )
        )

    def definitions(self) -> dict[str, tuple[str, ...]]:
        ids = sorted({item_id for item_id, _ in self._entries})
        return {item_id: self.versions(item_id) for item_id in ids}

    def manifest(
        self,
        refs: Sequence[tuple[str, str] | str],
    ) -> ExpectationManifest:
        """Build a manifest from explicit `(id, version)` or `id` references."""
        expectations: list[Expectation] = []
        aggregates: list[AggregateExpectation] = []
        for ref in refs:
            if isinstance(ref, str):
                expectation_id, version = ref, "1"
            else:
                expectation_id, version = ref
            item = self.get(expectation_id, version=version)
            if isinstance(item, AggregateExpectation):
                aggregates.append(item)
            else:
                expectations.append(item)
        return build_expectation_manifest(expectations, aggregates)


__all__ = [
    "AggregateExpectation",
    "AggregateOp",
    "ArtifactTypeField",
    "Expectation",
    "ExpectationAction",
    "ExpectationManifest",
    "ExpectationOp",
    "ExpectationRegistry",
    "ExpectationResult",
    "ExpectationViolation",
    "build_expectation_manifest",
]
