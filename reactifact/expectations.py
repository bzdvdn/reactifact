"""Typed artifact-level expectations attached to Flow nodes.

An `Expectation` is a pre-registered check over an artifact produced by a node.
Expectations are evaluated before the runtime commits the node's patch:

- `ExpectationAction.BLOCK` raises `ExpectationViolation` (no commit);
- `ExpectationAction.FLAG` records a typed `ExpectationResult` artifact and a
  trace decision, letting the run continue for adversarial/post-hoc analysis.

The flow's `ExpectationManifest` is content-addressed and recorded in the
Context/receipt before execution, so a receipt can be checked against the
expectations that were committed to in advance.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .artifacts import Artifact
from .hashing import content_hash

_MISSING = object()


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


class ExpectationAction(StrEnum):
    """What to do when an expectation fails."""

    BLOCK = "block"
    FLAG = "flag"


class Expectation(BaseModel):
    """One typed expectation over a produced artifact (or a dotted field)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str = ""
    #: Artifact model class (or its name). Empty applies to every produced model.
    artifact_type: str = ""
    #: Dotted attribute/key path; empty checks the whole artifact data.
    field: str = ""
    op: ExpectationOp
    value: Any = None
    message: str = ""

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

    @model_validator(mode="after")
    def _validate_op(self) -> Expectation:
        if self.op is ExpectationOp.MATCHES and not isinstance(self.value, str):
            raise ValueError("MATCHES expects a regex string value")
        if self.op in {ExpectationOp.IN, ExpectationOp.NOT_IN} and not isinstance(
            self.value, (list, tuple, set, frozenset, dict, str)
        ):
            raise ValueError("IN/NOT_IN expects a sequence/mapping/string value")
        return self


class ExpectationResult(BaseModel):
    """Typed outcome of evaluating one expectation against one artifact."""

    expectation_id: str
    artifact_id: str = ""
    artifact_type: str = ""
    artifact_version: int = 0
    passed: bool
    op: ExpectationOp
    field: str = ""
    expected: str = ""
    actual: str = ""
    message: str = ""
    manifest_sha256: str = ""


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

    @model_validator(mode="after")
    def _unique_ids(self) -> ExpectationManifest:
        ids = [item.id for item in self.expectations]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"duplicate expectation id(s): {', '.join(duplicates)}")
        return self

    def digest(self) -> str:
        payload = self.model_dump(mode="json")
        payload["expectations"] = sorted(
            payload["expectations"], key=lambda item: item["id"]
        )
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
) -> ExpectationManifest:
    """Build a deterministic manifest (sorted by expectation id)."""
    return ExpectationManifest(
        expectations=sorted(expectations, key=lambda item: item.id)
    )


def _resolve_field(data: Any, path: str) -> Any:
    if not path:
        return data
    current: Any = data
    for part in path.split("."):
        if part == "":
            return _MISSING
        if isinstance(current, Mapping):
            if part not in current:
                return _MISSING
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return _MISSING
            current = current[index]
        elif hasattr(current, part):
            current = getattr(current, part)
        else:
            return _MISSING
    return current


def _display(value: Any) -> str:
    if value is _MISSING:
        return "<missing>"
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 — best-effort display for diagnostics
        return repr(value)


def _compare(op: ExpectationOp, actual: Any, expected: Any) -> tuple[bool, str]:
    if op is ExpectationOp.EXISTS:
        return actual is not _MISSING and actual is not None, ""
    if op is ExpectationOp.NOT_EXISTS:
        return actual is _MISSING or actual is None, ""
    if actual is _MISSING:
        return False, "field is missing"
    try:
        if op is ExpectationOp.EQ:
            passed = actual == expected
        elif op is ExpectationOp.NE:
            passed = actual != expected
        elif op is ExpectationOp.IN:
            passed = actual in expected
        elif op is ExpectationOp.NOT_IN:
            passed = actual not in expected
        elif op is ExpectationOp.GT:
            passed = actual > expected
        elif op is ExpectationOp.GE:
            passed = actual >= expected
        elif op is ExpectationOp.LT:
            passed = actual < expected
        elif op is ExpectationOp.LE:
            passed = actual <= expected
        elif op is ExpectationOp.CONTAINS:
            passed = expected in actual
        elif op is ExpectationOp.MATCHES:
            passed = re.search(str(expected), str(actual)) is not None
        else:  # pragma: no cover - enum exhaustiveness
            passed = False
    except (TypeError, ValueError) as exc:
        return False, f"comparison error: {type(exc).__name__}: {exc}"
    return bool(passed), ""


def evaluate_expectation(
    expectation: Expectation,
    artifact: Artifact[Any] | BaseModel | Any,
    *,
    artifact_id: str = "",
    artifact_type: str = "",
    artifact_version: int = 0,
    manifest_sha256: str = "",
) -> ExpectationResult | None:
    """Evaluate one expectation; `None` when its `artifact_type` does not match."""
    if isinstance(artifact, Artifact):
        data = artifact.data
        artifact_id = artifact.id
        artifact_version = artifact.version
    else:
        data = artifact
    actual_type = artifact_type or type(data).__name__
    if expectation.artifact_type and expectation.artifact_type != actual_type:
        return None
    actual = _resolve_field(data, expectation.field)
    passed, error = _compare(expectation.op, actual, expectation.value)
    expected_show = (
        ""
        if expectation.op in {ExpectationOp.EXISTS, ExpectationOp.NOT_EXISTS}
        else _display(expectation.value)
    )
    actual_show = _display(actual)
    if passed:
        message = ""
    elif expectation.message:
        message = expectation.message
    elif error:
        message = f"{expectation.field or 'artifact'}: {error}"
    else:
        target = expectation.field or "artifact"
        message = (
            f"{target}: expected {expectation.op.value} {expected_show}, "
            f"got {actual_show}"
        )
    return ExpectationResult(
        expectation_id=expectation.id,
        artifact_id=artifact_id,
        artifact_type=actual_type,
        artifact_version=artifact_version,
        passed=passed,
        op=expectation.op,
        field=expectation.field,
        expected=expected_show,
        actual=actual_show,
        message=message,
        manifest_sha256=manifest_sha256,
    )


__all__ = [
    "Expectation",
    "ExpectationAction",
    "ExpectationManifest",
    "ExpectationOp",
    "ExpectationResult",
    "ExpectationViolation",
    "build_expectation_manifest",
    "evaluate_expectation",
]
